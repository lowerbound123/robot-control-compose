"""Read-only queries on the private TUI socket. Only preview descriptors cross IPC."""
from concurrent.futures import Future, TimeoutError as FutureTimeout
from dataclasses import dataclass
from pathlib import Path
from threading import Event, Lock, Thread
import time

from rc_policy_sdk.images import ImagePool, map_images

from .completion_service import worker_binding
from .config import PolicyRegistry
from .telemetry import CAMERAS


class ParentQueries:
    def __init__(self, controller):
        self.controller = controller
        self.runtime = getattr(controller, 'runtime', None)
        self._lock = Lock()
        self._pools = {}
        self._leases = {}
        self._serial = 0
        self._closed = Event()

    def handle(self, method, params):
        if method == 'query_monitor':
            result = self.controller.monitor_snapshot()
            return {**result, **{key: [float(v) for v in result[key]] for key in ('qpos', 'epos')
                                 if result.get(key) is not None}}
        if method == 'query_camera':
            return self._camera(params.get('known', {}))
        if method == 'query_camera_release':
            with self._lock:
                self._release(params['lease'])
            return True
        if method == 'query_completion':
            catalog = self.controller.completion_snapshot()
            entries = {}
            for name, entry in catalog['instances'].items():
                entries[name] = {k: v for k, v in entry.items() if k != 'worker'}
                entries[name]['binding'] = worker_binding(entry.get('worker'))
            return {**catalog, 'instances': entries}
        if method == 'query_complete_path':
            instance, binding = params['instance'], tuple(params['binding'])
            worker = self._bound(instance, binding)
            result = worker.complete_path(params['selector'], params['prefix'], timeout=params['timeout'])
            self._bound(instance, binding)
            return result
        raise ValueError(f'unknown TUI query {method!r}')

    def _bound(self, instance, binding):
        entry = self.controller.completion_snapshot()['instances'].get(instance, {})
        worker = entry.get('worker')
        if worker is None or worker_binding(worker) != binding:
            raise RuntimeError('实例已变化；路径建议已过期')
        return worker

    def _camera(self, known):
        frames = self.controller.robot.camera_preview_snapshot()
        with self._lock:
            if self._closed.is_set() or self._leases:
                raise RuntimeError('camera preview reader unavailable')
            metadata, descriptors, leases = {}, {}, []
            try:
                for camera in CAMERAS:
                    if camera not in frames:
                        continue
                    frame = frames[camera]
                    metadata[camera] = {k: v for k, v in frame.items() if k != 'image'}
                    if known.get(camera) == _frame_key(frame):
                        continue
                    pool = self._pools.get(camera)
                    if pool is None:
                        pool = ImagePool(cameras=(camera,), slots=1)
                        if self.runtime is not None:
                            # The TUI runs in this RC container. Record its reader
                            # before the first named segment can survive a crash.
                            self.runtime.record_pool(pool.pool_id,
                                                     reader_container_id=self.runtime.rc_container_id)
                        self._pools[camera] = pool
                    if self._closed.is_set():
                        raise RuntimeError('camera preview reader unavailable')
                    if not pool.publish(camera, frame['image'], frame['timestamp']):
                        raise RuntimeError('camera preview buffer busy')
                    lease = pool.acquire()
                    leases.append(lease)
                    descriptors.update(lease.descriptors)
            except BaseException:
                for lease in leases:
                    lease.release()
                raise
            token = None
            if leases:
                self._serial += 1
                token = self._serial
                self._leases[token] = leases
            return {'frames': metadata, 'images': descriptors, 'lease': token}

    def _release(self, token):
        for lease in self._leases.pop(token, ()):
            lease.release()

    def close(self, deadline=None):
        """Seal admission after reader exit and clean up within RC's shutdown budget."""
        self._closed.set()
        if self._lock.acquire(blocking=False):
            try:
                if not self._pools:
                    return
            finally:
                self._lock.release()
        if deadline is None:
            self._cleanup()
            return
        # Filesystem I/O can stall either an existing publisher or journal
        # removal itself. Keep the journal until every segment is disposed.
        done = Future()

        def cleanup():
            try:
                self._cleanup()
            except BaseException as exc:
                done.set_exception(exc)
            else:
                done.set_result(None)

        Thread(target=cleanup, name='tui-preview-cleanup', daemon=True).start()
        try:
            done.result(timeout=max(0., deadline - time.monotonic()))
        except FutureTimeout as exc:
            raise TimeoutError('本地终端预览资源清理超过退出期限') from exc

    def _cleanup(self):
        with self._lock:
            for token in list(self._leases):
                self._release(token)
            for pool in self._pools.values():
                pool.close()
                if self.runtime is not None:
                    self.runtime.forget_pool(pool.pool_id)
            self._pools.clear()


def _frame_key(frame):
    return [frame.get('connector_generation'), frame['sequence'], frame['timestamp']]


@dataclass(frozen=True)
class _Worker:
    peer: object
    instance: str
    completion_binding: tuple

    def complete_path(self, selector, prefix, timeout):
        return self.peer.request('query_complete_path', instance=self.instance,
                                 binding=self.completion_binding, selector=selector,
                                 prefix=prefix, timeout=timeout).result()


class Queries:
    """Methods called by LivePreview and CompletionService background samplers."""
    def __init__(self, peer, initial):
        self.peer = peer
        self.robot = self
        directory = initial.get('policy_directory')
        from .policy_sources import resolve_policy_sources
        self.registry = (PolicyRegistry(Path(directory), sources=resolve_policy_sources(
            directory, initial.get("policy_sources", {}), {})) if directory else None)
        self._frames = {}
        self._initial_generation = initial.get('generation', 0)

    @property
    def generation(self):
        return self.peer.state.get('generation', self._initial_generation)

    def monitor_snapshot(self):
        return self.peer.request('query_monitor').result()

    def completion_snapshot(self):
        catalog = self.peer.request('query_completion').result()
        for name, entry in catalog['instances'].items():
            binding = entry.get('binding')
            entry['worker'] = _Worker(self.peer, name, tuple(binding)) if binding is not None else None
        return catalog

    def camera_preview_snapshot(self):
        previous = self._frames
        known = {key: _frame_key(frame) for key, frame in previous.items()}
        response = self.peer.request('query_camera', known=known).result()
        token = response['lease']
        try:
            copies = {}
            if response['images']:
                with map_images(response['images']) as images:
                    for name in images:
                        pixels = images[name].copy()
                        pixels.flags.writeable = False
                        copies[name] = pixels
            frames = {key: dict(frame, image=copies[key] if key in copies else previous[key]['image'])
                      for key, frame in response['frames'].items()}
        finally:
            if token is not None:
                self.peer.request('query_camera_release', lease=token).result()
        self._frames = frames
        return frames
