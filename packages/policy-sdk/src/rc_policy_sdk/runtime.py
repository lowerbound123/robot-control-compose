"""Policy metadata, deferred control tools and RC-owned external image leases."""
from contextlib import contextmanager
import inspect
import queue
import threading
import time
from uuid import uuid4

from .events import PolicyEvent
from concurrent.futures import ThreadPoolExecutor

from .wire import receive_message
from .outbox import PrioritySender
from .control import merge_control_requests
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


class PolicyRuntime:
    def __init__(self, channel, message=None):
        self.channel = channel
        message = message or {}
        self.performance = trace(message)
        metadata = message.get('runtime', {})
        self.observation_id = metadata.get('observation_id', str(message.get('request_id', 'initialization')))
        self.consumed_actions = metadata.get('consumed_actions', 0)
        self.control_epoch = metadata.get('control_epoch', message.get('generation', 0))
        self.config_version = message.get('config_version', 1)
        self.action_stats = metadata.get('action_stats', {})
        self.defer_action_transition = metadata.get('defer_action_transition') is True
        self.context_id = message.get('context_id', getattr(channel, 'context_id', None))
        self._globals = getattr(channel, 'global_proxy', None)
        self._inference_thread = None
        self._control_requests = []
        self._log_identity = {key: message[key] for key in ('request_id', 'generation') if key in message}

    def emit_event(self, event: PolicyEvent) -> str:
        """Publish one immutable event on the bounded worker channel."""
        self._check_context()
        if not getattr(self.channel, 'policy_events_v1', False):
            raise RuntimeError('runtime.emit_event() requires policy_events_v1')
        if not isinstance(event, PolicyEvent):
            raise TypeError('emit_event expects a PolicyEvent')
        identity = uuid4().hex
        version = getattr(self.channel, 'config_version', None)
        self.channel.send({'type': 'structured_event', 'document': event.document(),
                           'event_id': identity, 'context_id': self.context_id,
                           'config_version': self.config_version if version is None else version})
        return identity

    def log_table(self, output, level='info') -> bool:
        """Best-effort local enqueue; never wait for socket delivery or an ACK."""
        from .tables import normalize_table_output, table_document_text
        self._check_context()
        if not getattr(self.channel, 'table_output_v1', False):
            raise RuntimeError('runtime.log_table() is unsupported; upgrade robot-control and rc-policy-sdk')
        if not isinstance(level, str) or level.lower() not in ('trace', 'debug', 'info', 'warning', 'error', 'critical'):
            raise ValueError('invalid table log level')
        result, document = normalize_table_output(output)
        version = getattr(self.channel, 'config_version', None)
        return self.channel.send_log({'type': 'log', 'level': level.lower(),
            'message': table_document_text(document), 'result': result, 'table_document': document,
            'context_id': self.context_id, 'config_version': self.config_version if version is None else version,
            **self._log_identity})

    @property
    def globals(self):
        proxy = self._globals
        if proxy is None:
            raise RuntimeError('global state is unsupported; upgrade robot-control and policy SDK')
        self._check_context()
        self.channel.check_globals()
        return proxy

    @contextmanager
    def _inference_scope(self):
        # Only the worker opens this scope, around the policy callback itself.
        self._inference_thread = threading.current_thread()
        try:
            yield
        finally:
            self._inference_thread = None

    def pause(self, reason: str = "") -> None:
        """Request a pause after this entire inference succeeds.

        This records a request locally; it does not wait for or interrupt RC.
        Keep returning valid actions so all subsequent chain stages can finish.
        Only the active policy callback thread may call this method.
        """
        if self._inference_thread is not threading.current_thread():
            raise RuntimeError("pause() is only available in the active policy() callback thread")
        if "pause" not in self.channel.runtime_tools:
            raise RuntimeError("host does not support runtime.pause(); upgrade robot-control")
        if not isinstance(reason, str):
            raise TypeError("pause reason must be a string")
        self._control_requests = merge_control_requests(
            self._control_requests, [{"type": "pause", "reason": reason}])

    def finish(self, message: str = "", *, outcome: str = "completed") -> None:
        """Report a task result after the entire inference/chain succeeds.

        Still return valid actions. RC discards this round's actions and pauses;
        an outstanding MCP policy wait also receives control and this result.
        Ordinary pause requests take precedence over finish requests.
        """
        if self._inference_thread is not threading.current_thread():
            raise RuntimeError("finish() is only available in the active policy() callback thread")
        if "finish" not in self.channel.runtime_tools:
            raise RuntimeError("host does not support runtime.finish(); upgrade robot-control")
        if not isinstance(message, str):
            raise TypeError("finish message must be a string")
        if outcome not in ("completed", "terminated"):
            raise ValueError("finish outcome must be completed or terminated")
        self._control_requests = merge_control_requests(self._control_requests, [
            {"type": "finish", "outcome": outcome, "message": message}])

    def _check_context(self):
        if self.context_id is not None and self.context_id != getattr(self.channel, "context_id", None):
            raise RuntimeError("policy context is no longer active")

    def _rpc(self, method, **payload):
        self._check_context()
        if self.context_id is not None:
            payload["context_id"] = self.context_id
        return self.channel.rpc(method, **payload)

    def register_remote(self, remote_id, endpoint, owner_id, model_id, instance_id=None):
        return self._rpc('register', remote_id=remote_id, endpoint=endpoint,
                                owner_id=owner_id, model_id=model_id, instance_id=instance_id)

    def update_remote(self, remote_id, generation):
        return self._rpc('generation', remote_id=remote_id, generation=generation)

    def retain_remote(self, remote_id, request_id, descriptors):
        return self._rpc('retain', remote_id=remote_id, request_id=request_id, images=descriptors)

    def release_images(self, remote_id, request_id):
        return self._rpc('released', remote_id=remote_id, request_id=request_id)


def invoke(function, args, runtime):
    if 'runtime' in inspect.signature(function).parameters:
        return function(*args, runtime=runtime)
    return function(*args)
