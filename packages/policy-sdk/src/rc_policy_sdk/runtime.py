"""Online worker transport; policy code uses pure service protocols."""
import queue
import threading
import time

from concurrent.futures import ThreadPoolExecutor

from .wire import receive_message
from .outbox import PrioritySender
from .performance import trace


class WorkerChannel:
    def __init__(self, connection):
        self.connection = connection
        self.commands = queue.Queue()
        self.observations = ThreadPoolExecutor(max_workers=1, thread_name_prefix='policy-observe')
        self.on_observe = None
        self.on_monitor = None
        self.on_monitor_gate = None
        self.sender = PrioritySender(connection)
        self.on_command = None
        self.on_command_gate = None
        self.on_command_resume = None
        self.context_id = None
        self.config_version = None
        self.table_output_v1 = False
        self.policy_events_v1 = False
        self.observations_gated = False
        self.reinitialize_enabled = False
        self.configure_fenced = False
        self.runtime_tools = frozenset()
        self._send_lock = threading.Lock()
        self._condition = threading.Condition()
        self._acks = {}
        self._global_acks = {}
        self._global_pending = set()
        self.global_memory = None
        self.global_proxy = None
        self._serial = 0
        self._closed = False
        self.reader = threading.Thread(target=self._read, name='policy-channel', daemon=True)
        self.reader.start()

    def send(self, message):
        self.sender.send(message)

    def send_monitor(self, message):
        return self.sender.send_monitor(message)

    def send_log(self, message):
        return self.sender.send_log(message, stage='worker')

    def _read(self):
        try:
            while True:
                message = receive_message(self.connection)
                trace(message, 'worker.channel_received')
                if message.get('type') == 'global_state_ack':
                    with self._condition:
                        if message.get('rpc_id') in self._global_pending:
                            self._global_acks[message['rpc_id']] = message
                        self._condition.notify_all()
                elif message.get('type') == 'resource_ack':
                    with self._condition:
                        self._acks[message['rpc_id']] = message
                        self._condition.notify_all()
                elif message.get('type') == 'policy_command':
                    if self.on_command:
                        self.on_command(message)
                elif message.get('type') == 'command_gate':
                    if self.on_command_gate:
                        self.on_command_gate()
                elif message.get('type') == 'command_resume':
                    if self.on_command_resume:
                        self.on_command_resume()
                elif message.get('type') == 'monitor':
                    if self.on_monitor:
                        self.on_monitor(message)
                elif message.get('type') == 'observe':
                    if self.on_observe and not self.observations_gated:
                        self.observations.submit(self.on_observe, message)
                else:
                    lifecycle = message.get("type") in ("update_config", "reset_context", "shutdown", "configure_prepare") or (message.get("type") == "reinit_release" and self.reinitialize_enabled)
                    if lifecycle and self.on_command_gate:
                        self.on_command_gate()
                    if lifecycle and self.on_monitor_gate:
                        self.on_monitor_gate()
                    if message.get("type") == "configure_prepare":
                        self.configure_fenced = True
                        self.observations_gated = True
                    if message.get("type") == "reinit_release" and self.reinitialize_enabled:
                        self.observations_gated = True
                    self.commands.put(message)
        except (EOFError, OSError):
            with self._condition:
                self._closed = True
                self._condition.notify_all()
            self.commands.put({'type': 'shutdown'})

    def rpc(self, method, **payload):
        with self._condition:
            self._serial += 1
            serial = self._serial
        self.send({'type': 'resource', 'rpc_id': serial, 'method': method, **payload})
        deadline = time.monotonic() + 15
        with self._condition:
            while serial not in self._acks:
                if self._closed or time.monotonic() >= deadline:
                    raise RuntimeError('RC external lease acknowledgement unavailable')
                self._condition.wait(.05)
            ack = self._acks.pop(serial)
        if ack.get('error'):
            raise RuntimeError(ack['error'])
        return ack.get('result')

    def barrier(self):
        self.observations.submit(lambda: None).result()

    def attach_globals(self, descriptor):
        from .global_state import SharedState, GlobalStateProxy
        self.global_memory = SharedState.attach(descriptor)
        self.global_binding = descriptor['binding']
        memory = self.global_memory
        binding = dict(self.global_binding)
        def check():
            if self.global_memory is not memory or self.global_binding != binding:
                raise RuntimeError('global state context is no longer active')
            self.check_globals()
        def patch(values, delete, expected_version):
            check()
            return self.global_patch(values, delete, expected_version, memory=memory, binding=binding)
        self.global_proxy = GlobalStateProxy(memory.snapshot, patch, check)

    def detach_globals(self):
        if self.global_memory is not None:
            self.global_memory.close()
        self.global_memory = None
        self.global_proxy = None

    def check_globals(self):
        if self._closed or self.global_memory is None or self.global_memory.closed:
            raise RuntimeError('global state session unavailable')

    def global_patch(self, values, delete, expected_version, *, memory=None, binding=None):
        from .global_state import GlobalStateConflict
        self.check_globals()
        memory = memory or self.global_memory
        binding = dict(self.global_binding if binding is None else binding)
        if self.global_memory is not memory or self.global_binding != binding:
            raise RuntimeError('global state context is no longer active')
        deadline = time.monotonic() + memory.descriptor['timeout_s']
        # Serialize request-id allocation AND enqueue to preserve per-session order.
        if not self._send_lock.acquire(timeout=max(0, deadline - time.monotonic())):
            raise TimeoutError('global state send lock timeout')
        try:
            with self._condition:
                self._serial += 1
                serial = self._serial
                self._global_pending.add(serial)
            try:
                self.sender.send(dict(type='global_state_request', rpc_id=serial, binding=binding,
                                      values=values, delete=delete, expected_version=expected_version),
                                 timeout=max(.001, deadline - time.monotonic()))
            except BaseException:
                with self._condition:
                    self._global_pending.discard(serial)
                    self._global_acks.pop(serial, None)
                raise
        finally:
            self._send_lock.release()
        try:
            with self._condition:
                while serial not in self._global_acks:
                    if self._closed or time.monotonic() >= deadline:
                        raise TimeoutError('global state acknowledgement unavailable; commit outcome uncertain')
                    self._condition.wait(max(0, deadline - time.monotonic()))
                ack = self._global_acks.pop(serial)
            if 'error' in ack:
                error = {'GlobalStateConflict': GlobalStateConflict, 'KeyError': KeyError,
                         'ValueError': ValueError, 'TypeError': TypeError, 'TimeoutError': TimeoutError}.get(ack.get('error_type'), RuntimeError)
                raise error(ack['error'])
            return ack['version']
        finally:
            with self._condition:
                self._global_pending.discard(serial)
                self._global_acks.pop(serial, None)
