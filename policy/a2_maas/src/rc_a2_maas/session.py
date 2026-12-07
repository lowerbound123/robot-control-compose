"""One persistent socket and one ordered request stream per policy context."""
import asyncio
from concurrent.futures import TimeoutError as FutureTimeoutError
import threading
import time

from .protocol import (MAX_BYTES, PROTOCOL, counter, decode_actions, monitor_values,
                       remaining, response_map, validate_ready)


class Session:
    def __init__(self, params):
        self.generation = self.seq = 0
        self._socket = None
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, name='a2-maas-socket', daemon=True)
        try:
            self._thread.start()
            timeout = params['connect_timeout_s']
            deadline = time.monotonic() + timeout
            reply = self._run(self._open(params['service_url'], params['robot_type'], timeout), deadline)
            self.slot_count, self.slot_stride = validate_ready(reply, params['robot_type'])
        except BaseException:
            self.close()
            raise

    async def _open(self, url, robot, timeout):
        from websockets.asyncio.client import connect
        self._socket = await connect(url, open_timeout=timeout, close_timeout=1, proxy=None,
                                     max_size=MAX_BYTES, compression=None)
        reply, _ = await self._exchange({'type': 'hello', 'protocol': PROTOCOL, 'robot_type': robot})
        return reply

    async def _exchange(self, message):
        import msgpack
        raw = msgpack.packb(message, use_bin_type=True)
        if len(raw) > MAX_BYTES:
            raise ValueError('A2 request exceeds 64 MiB')
        sent_at = time.monotonic()
        await self._socket.send(raw)
        return response_map(await self._socket.recv()), sent_at

    def _run(self, coroutine, deadline):
        try:
            timeout = remaining(deadline)
        except TimeoutError:
            coroutine.close()
            raise
        future = asyncio.run_coroutine_threadsafe(coroutine, self._loop)
        try:
            response = future.result(timeout=timeout)
        except FutureTimeoutError:
            future.cancel()
            raise TimeoutError('A2 MaaS request exceeded its deadline') from None
        remaining(deadline)
        return response

    def _request(self, op, generation, payload, deadline):
        seq = self.seq + 1
        reply, sent_at = self._run(self._exchange(dict(payload, type=op, generation=generation, seq=seq)), deadline)
        if not counter(reply.get('seq'), seq) or not counter(reply.get('generation'), generation):
            raise ValueError('A2 response sequence or generation mismatch')
        self.seq = seq
        return reply, sent_at

    def predict(self, request, deadline):
        reply, sent_at = self._request('predict', self.generation, request, deadline)
        if reply.get('type') != 'actions':
            raise ValueError('expected A2 actions response')
        actions = decode_actions(reply.get('actions'))
        metrics = monitor_values(reply.get('monitor'))
        metrics['request_roundtrip_ms'] = (time.monotonic() - sent_at) * 1000
        return actions, metrics

    def lifecycle(self, op, deadline):
        generation = self.generation + 1
        reply, _ = self._request(op, generation, {}, deadline)
        if reply.get('type') != 'ack' or reply.get('op') != op:
            raise ValueError('invalid A2 lifecycle acknowledgment')
        self.generation = generation

    async def _shutdown(self):
        if self._socket is not None:
            await self._socket.close()
        tasks = asyncio.all_tasks() - {asyncio.current_task()}
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def close(self):
        if self._loop.is_closed():
            return
        if self._thread.ident is None:
            self._loop.close()
            return
        try:
            asyncio.run_coroutine_threadsafe(self._shutdown(), self._loop).result()
        finally:
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join()
            self._loop.close()
