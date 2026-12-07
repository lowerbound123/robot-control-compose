"""Local services and synchronous execution of the same public policy class."""
import copy
import json
from pathlib import Path
import threading
from uuid import uuid4
from .catalog import validate_runtime_policy
from .commands import command_specs, resolve_handlers, validate_arguments, parse_command
from .configuration import command_candidate, validate_candidate
from .context import PolicyCall, PolicyIdentity
from .events import PolicyEvent
from .global_data import GlobalStateConflict, GlobalStateProxy, encode, decode, validate_key
from .services import PolicyServices, UnsupportedCapabilityError
from .session import PolicySession
from .serialization import encode_message, _object
from .tables import Table, TableOutput, normalize_table_output


class InMemoryGlobalState:
    def __init__(self, values=None):
        self._values = decode(encode({} if values is None else values))
        self._version = 1
        self._lock = threading.RLock()

    def snapshot(self):
        with self._lock:
            return self._version, copy.deepcopy(self._values)

    def patch(self, values, delete=(), expected_version=None):
        # Use the same validator as the online global-state binding.
        return GlobalStateProxy(self.snapshot, self._patch).patch(values, delete, expected_version)

    def _patch(self, values, delete, expected_version):
        with self._lock:
            if expected_version is not None and expected_version != self._version:
                raise GlobalStateConflict('global state version changed')
            candidate = copy.deepcopy(self._values)
            for key in delete:
                validate_key(key)
                del candidate[key]
            candidate.update(values)
            self._values = decode(encode(candidate))
            self._version += 1
            return self._version


class LocalEventCollector:
    def __init__(self, binding, sink=None):
        self._binding, self._sink = binding, sink
        self._records = []
        self._lock = threading.Lock()

    @property
    def records(self):
        with self._lock:
            return copy.deepcopy(self._records)

    def emit(self, event):
        with self._binding._lock:
            self._binding._check()
            if not isinstance(event, PolicyEvent):
                raise TypeError('events.emit expects PolicyEvent')
            identity = uuid4().hex
            record = dict(event_id=identity, context_id=self._binding.identity.context_id,
                          config_version=self._binding.config_version, document=event.document())
            with self._lock:
                self._records.append(record)
            if self._sink is not None:
                self._sink(copy.deepcopy(record))
            return identity


class LocalLogCollector:
    def __init__(self, binding):
        self._binding = binding
        self._records = []
        self._lock = threading.Lock()

    @property
    def records(self):
        with self._lock:
            return copy.deepcopy(self._records)

    def log_table(self, output, level='info'):
        from .tables import normalize_table_output
        with self._binding._lock:
            self._binding._check()
            if not isinstance(level, str) or level.lower() not in ('trace', 'debug', 'info', 'warning', 'error', 'critical'):
                raise ValueError('invalid table log level')
            result, document = normalize_table_output(output)
            with self._lock:
                self._records.append(dict(level=level.lower(), result=result, table_document=document,
                    context_id=self._binding.identity.context_id, config_version=self._binding.config_version))
            return True


class UnsupportedImageLeases:
    supported = False

    def _unsupported(self, *args, **kwargs):
        raise UnsupportedCapabilityError('local services do not provide external POSIX image leases')

    descriptors = register_remote = update_remote = retain_remote = release_images = _unsupported


class _BoundImageLeases:
    def __init__(self, binding, backend):
        self._binding, self._backend = binding, backend

    @property
    def supported(self):
        self._binding._check()
        return self._backend.supported

    def _invoke(self, method, *args, **kwargs):
        with self._binding._lock:
            self._binding._check()
            return getattr(self._backend, method)(*args, **kwargs)

    def descriptors(self, images):
        return self._invoke('descriptors', images)
    def register_remote(self, *args, **kwargs):
        return self._invoke('register_remote', *args, **kwargs)
    def update_remote(self, *args, **kwargs):
        return self._invoke('update_remote', *args, **kwargs)
    def retain_remote(self, *args, **kwargs):
        return self._invoke('retain_remote', *args, **kwargs)
    def release_images(self, *args, **kwargs):
        return self._invoke('release_images', *args, **kwargs)


class LocalPolicyServices(PolicyServices):
    def __init__(self, *, source_id, instance_id, policy_root, context_id=None,
                 config_version=1, globals=None, event_sink=None, image_leases=None):
        self._closed = False
        self._lock = threading.RLock()
        self.identity = PolicyIdentity(source_id, instance_id, context_id or uuid4().hex)
        self.policy_root = Path(policy_root).resolve()
        self.config_version = config_version
        self.global_store = globals if globals is not None else InMemoryGlobalState()
        def snapshot():
            with self._lock:
                self._check()
                return self.global_store.snapshot()
        def patch(values, delete, version):
            with self._lock:
                self._check()
                return self.global_store.patch(values, delete, version)
        self.globals = GlobalStateProxy(snapshot, patch, self._check)
        self.events = LocalEventCollector(self, event_sink)
        self.logs = LocalLogCollector(self)
        self.image_leases = _BoundImageLeases(self, image_leases if image_leases is not None else UnsupportedImageLeases())

    def _check(self):
        if self._closed:
            raise RuntimeError('policy service context is closed')

    def close(self):
        with self._lock:
            self._closed = True


class OfflinePolicySession:
    def __init__(self, factory, *, config, source_id, policy_root, globals=None,
                 event_sink=None, image_leases=None):
        self._lock = threading.RLock()
        self.factory = factory
        self.source_id = source_id
        self.policy_root = Path(policy_root).resolve()
        self._globals = globals if globals is not None else InMemoryGlobalState()
        self._event_sink, self._image_leases = event_sink, image_leases
        self._session = None
        self._closed = False
        self._failed = False
        self.paused = False
        self.last_control = None
        self._last_epoch = None
        self._consumed = 0
        initial = copy.deepcopy(config)
        if not isinstance(initial, dict):
            raise ValueError('offline policy config must be an object')
        validate_runtime_policy(initial, source_id, initial.get('id'))
        self._start(initial, 1)

    def _start(self, config, version):
        services = LocalPolicyServices(source_id=self.source_id, instance_id=config['id'],
            policy_root=self.policy_root, config_version=version, globals=self._globals,
            event_sink=self._event_sink, image_leases=self._image_leases)
        self._session = PolicySession(self.factory, config, services=services, config_version=version)
        try:
            self._session.initialize()
            self._refresh_export()
        except BaseException:
            self._failed = True
            self._session.close()
            raise

    @property
    def policy(self): return self._session.policy
    @property
    def config(self): return self._session.config
    @property
    def services(self): return self._session.services
    @property
    def config_version(self): return self._session.config_version
    @property
    def state(self):
        return 'FAILED' if self._failed else 'CLOSED' if self._closed else self._session.state

    def _ready(self):
        if self._failed or self._closed:
            raise RuntimeError('offline session is ' + self.state)
        self._session._ready()

    def _call(self, *, observation_id, consumed_actions, control_epoch, action_stats=None,
              config_version=None, context_id=None):
        call = PolicyCall(observation_id, consumed_actions, control_epoch,
            self.config_version if config_version is None else config_version,
            self.services.identity.context_id if context_id is None else context_id,
            {} if action_stats is None else action_stats)
        if call.config_version != self.config_version or call.context_id != self.services.identity.context_id:
            raise ValueError('stale context or configuration version')
        if self._last_epoch is not None and (control_epoch < self._last_epoch or
                (control_epoch == self._last_epoch and consumed_actions < self._consumed)):
            raise ValueError('epoch or consumed_actions moved backwards')
        self._last_epoch, self._consumed = control_epoch, consumed_actions
        return call

    def step(self, state, action_chunk, images, *, observation_id, consumed_actions, control_epoch, **metadata):
        with self._lock:
            self._ready()
            if self.paused:
                raise RuntimeError('offline policy is paused; explicitly resume before step')
            call = self._call(observation_id=observation_id, consumed_actions=consumed_actions,
                              control_epoch=control_epoch, **metadata)
            try:
                result = self._session.step(state, action_chunk, images, call=call)
            except BaseException:
                self._failed = True
                raise
            if result.control is not None:
                self.paused, self.last_control = True, result.control
            return result

    def observe(self, state, images, *, observation_id, consumed_actions, control_epoch, **metadata):
        with self._lock:
            self._ready()
            if not self._session.wants_observations():
                raise UnsupportedCapabilityError('policy does not accept observations')
            call = self._call(observation_id=observation_id, consumed_actions=consumed_actions,
                              control_epoch=control_epoch, **metadata)
            try:
                return self._session.observe(state, images, call=call)
            except BaseException:
                self._failed = True
                raise

    def monitor(self):
        from .monitor import normalize_snapshot
        with self._lock:
            self._ready()
            if not self.policy.capabilities.monitor:
                raise UnsupportedCapabilityError('policy does not support monitor')
            return normalize_snapshot(self.policy.monitor())

    def _refresh_export(self):
        from .config_export import export_config
        self._config_export = export_config(self.policy, self.config)

    def export_config(self):
        with self._lock:
            self._ready()
            return copy.deepcopy(self._config_export)

    def reset(self):
        with self._lock:
            self._ready()
            try:
                self._session.reset()
            except BaseException:
                self._failed = True
                raise
            self.paused = True

    def resume(self):
        with self._lock:
            self._ready()
            try:
                self._session.resume()
            except BaseException:
                self._failed = True
                raise
            self.paused, self.last_control = False, None

    def configure(self, key, raw_value):
        with self._lock:
            self._ready()
            candidate, effect = self._session.prepare_configure(key, raw_value)
            if effect == 'reinitialize':
                self.reinitialize(candidate)
            else:
                validate_runtime_policy(candidate, self.source_id, self.services.identity.instance_id)
                try:
                    self._session.apply_config(candidate, effect=effect)
                    self._refresh_export()
                except BaseException:
                    self._failed = True
                    raise
                if effect == 'reset':
                    self.paused = True
            return copy.deepcopy(self.config)

    def reinitialize(self, config=None):
        with self._lock:
            self._ready()
            candidate = copy.deepcopy(self.config if config is None else config)
            validate_candidate(self.config, candidate, 'reinitialize')
            validate_runtime_policy(candidate, self.source_id, self.services.identity.instance_id)
            self._session.validate_config(candidate)
            version = self.config_version + 1
            try:
                self._session.close()
                self._session = None
                self._start(candidate, version)
            except BaseException:
                self._failed = True
                raise
            self.paused = True

    def command(self, name, *args):
        with self._lock:
            self._ready()
            specs = command_specs(self.config)
            if name not in specs:
                raise ValueError('unknown policy command: ' + name)
            spec = specs[name]
            validate_arguments(list(args), spec)
            effect = spec.get('effect')
            if effect in ('reload_policy', 'reload_all_policy'):
                raise UnsupportedCapabilityError('offline cold reload requires a new interpreter')
            handlers = resolve_handlers(self.policy, {name: spec})
            try:
                result = handlers[name](*args)
            finally:
                handlers.clear()
            document = None
            if isinstance(result, TableOutput):
                result, document = normalize_table_output(result)
            result = json.loads(encode_message({'result': result})[4:], object_pairs_hook=_object)['result']
            if effect in ('update_config', 'reinitialize_policy'):
                candidate = command_candidate(self.config, effect, result)
                if effect == 'reinitialize_policy':
                    self.reinitialize(candidate)
                else:
                    self._session.validate_config(candidate)
                    try:
                        self._session.apply_config(candidate)
                        self._refresh_export()
                    except BaseException:
                        self._failed = True
                        raise
            return result if document is None else TableOutput(result, [Table(**table) for table in document['tables']])

    def execute(self, line):
        name, args = parse_command(line, command_specs(self.config))
        return self.command(name, *args)

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                if self._session is not None:
                    self._session.close()
            except BaseException:
                self._failed = True
                raise

    def __enter__(self):
        self._ready()
        return self

    def __exit__(self, *exc):
        self.close()
