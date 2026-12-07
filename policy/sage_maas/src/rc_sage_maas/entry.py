"""Worker callbacks. Only RC installs, publishes and consumes action targets."""
import threading
from time import monotonic

import numpy as np
from rc_policy_sdk.actions import ActionChunk, normalize_actions
from rc_policy_sdk import BasePolicy, PolicyCapabilities, FinishRequest

from .errors import EpisodeStopped
from .configuration import configure_candidate, load_service, replan_interval, text_field, transition, validate_config
from .transport.configuration import resolve_config_path


class SagePolicy(BasePolicy):
    capabilities = PolicyCapabilities(observe=True, monitor=True, configure=True, resume=True)
    embodiment = 'arx_acone'

    def __init__(self, *, backend_factory=None):
        self._backend_factory = backend_factory
        self.backend = None
        self._closed = False

    def validate_config(self, candidate, *, policy_root):
        validate_config(candidate)
        load_service(candidate['params']['model_config_path'], policy_root, candidate['id'], self.embodiment)

    def initialize(self, config, *, services):
        super().initialize(config, services=services)
        validate_config(config)
        self.root = services.policy_root
        params = config['params']
        service = load_service(params['model_config_path'], self.root, config['id'], self.embodiment)
        service.update(connect_timeout_s=params['connect_timeout_s'], close_timeout_s=2.)
        factory = self._backend_factory
        if factory is None:
            from .backend import SageBackend
            factory = SageBackend
        self.backend = factory({'service': service})
        self.task = params['task']
        self.stopped = self.failed = False
        self._lock = threading.Lock()
        self._pending_request = None
        self._metrics = dict(request_count=0, inference_count=0, predict_ms='—', cached_actions=0, context_state='ready')
        self.backend.load()
        self.last_rows = self.backend.contract.horizon
        replan_interval(params, self.last_rows)

    def _record(self, **updates):
        with self._lock:
            self._metrics.update(updates)

    def check_health(self):
        self.backend.check_health()
        if self.failed:
            raise RuntimeError('Sage MaaS inference failed; cold reload required')

    def reset(self):
        self.check_health()
        self.backend.reset_episode()
        self.last_rows = self.backend.contract.horizon
        replan_interval(self.policy_config['params'], self.last_rows)
        self.stopped = False
        self.task = self.policy_config['params']['task']
        self._record(cached_actions=0, context_state='ready')

    def step(self, state, action_chunk, images, *, call):
        runtime = call
        p = self.policy_config['params']
        backend = self.backend
        self.check_health()
        if p['task'] != self.task:
            self.reset()
            action_chunk = []
        if self.stopped:
            raise RuntimeError('remote episode stopped; resume before inference')
        old = normalize_actions(action_chunk, 'qpos', allow_empty=True).actions
        horizon = backend.contract.horizon
        x = replan_interval(p, horizon)
        if len(old) > max(0, self.last_rows - x):
            if backend.contract.history:
                backend.contract.observe_history(images)
            self._record(cached_actions=len(old))
            return self.make_result(action_chunk)
        timeout = p['inference_timeout_s']
        started = monotonic()
        with self._lock:
            self._pending_request = (started, started + timeout)
            self._metrics['last_submission_actions'] = runtime.consumed_actions
            self._metrics['request_count'] += 1
        new = None
        try:
            new = backend.infer(state['qpos'], images, self.task, timeout)
        except EpisodeStopped as stop:
            self.stopped = True
            self._record(cached_actions=0, context_state='stopped')
            return self.make_result(np.asarray(state['qpos'], dtype=np.float32).reshape(1, 14),
                                    control=FinishRequest(str(stop), outcome='terminated'))
        except Exception:
            self.failed = True
            self._record(context_state='failed', cached_actions=0)
            raise
        finally:
            with self._lock:
                self._pending_request = None
                self._metrics['predict_ms'] = (monotonic() - started) * 1000
                if new is not None:
                    self.last_rows = len(new)
                    self._metrics['inference_count'] += 1
        if p['pipelined'] and len(old):
            blend = transition(p)
            if runtime.defer_action_transition:
                self._record(cached_actions=len(new))
                return self.make_result(ActionChunk(new, ('qpos',) * len(new), transition=blend))
            new = blend.apply(old, new)
        self._record(cached_actions=len(new))
        return self.make_result(new)

    def resume(self):
        self.check_health()
        if self.stopped:
            self.reset()
        self._record(cached_actions=0)

    def monitor(self):
        with self._lock:
            metrics = dict(self._metrics)
            pending = self._pending_request
            now = monotonic()
            metrics.update(pending=int(pending is not None), last_chunk_rows=self.last_rows,
                           pending_age_ms=(now - pending[0]) * 1000 if pending else 0.,
                           pending_remaining_ms=max(0., pending[1] - now) * 1000 if pending else 0.)
        backend = self.backend
        params = self.policy_config['params']
        horizon = backend.contract.horizon
        return {**metrics, **backend.monitor(), 'robot_type': self.embodiment, 'model': backend.service['model'][:512],
                'revision': backend.revision, 'horizon': horizon, 'task': self.task[:512],
                'pipelined': int(params['pipelined']), 'trunk_mode': params['trunk_mode'],
                'replan_every_actions': replan_interval(params, horizon)}

    def wants_observations(self):
        return bool(self.backend.contract.history)

    def observe(self, state, images, *, call):
        if not self.stopped and not self.failed and self.policy_config['params']['task'] == self.task:
            self.backend.contract.observe_history(images)

    def switch_task(self, task):
        return {'params.task': text_field(task, 'task')}

    def switch_model(self, config_path):
        path = resolve_config_path(config_path, self.root)
        load_service(path, self.root, self.policy_config['id'], self.embodiment)
        selected = path.relative_to(self.root) if path.is_relative_to(self.root) else path
        return {'params.model_config_path': str(selected)}

    def configure(self, candidate, key, raw_value, callback):
        configure_candidate(candidate, key, raw_value, callback, policy_root=self.root,
                            embodiment=self.embodiment, horizon=self.backend.contract.horizon)

    def close(self):
        BasePolicy.close(self)
        if not self._closed:
            self._closed = True
            if self.backend is not None:
                self.backend.close()
