"""Worker callbacks. Only RC installs, publishes and consumes action targets."""
import threading
from time import monotonic

import numpy as np
from rc_policy_sdk.actions import ActionChunk, normalize_actions

from .errors import EpisodeStopped
from .configuration import load_service, replan_interval, text_field, transition, validate_config


class SagePolicy:
    def __init__(self, config, root, embodiment):
        from .backend import SageBackend
        validate_config(config)
        self.root, self.embodiment = root, embodiment
        self.config = config
        params = config['params']
        service = load_service(params['model_config_path'], root, config['id'], embodiment)
        service.update(connect_timeout_s=params['connect_timeout_s'], close_timeout_s=2.)
        self.backend = SageBackend({'service': service})
        self.task = params['task']
        self.stopped = self.failed = False
        self._lock = threading.Lock()
        self._pending_request = None
        self._metrics = dict(request_count=0, inference_count=0, predict_ms='—', cached_actions=0, context_state='ready')
        try:
            self.backend.load()
            self.last_rows = self.backend.contract.horizon
            replan_interval(params, self.last_rows)
        except BaseException:
            self.backend.close()
            raise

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
        replan_interval(self.config['params'], self.last_rows)
        self.stopped = False
        self.task = self.config['params']['task']
        self._record(cached_actions=0, context_state='ready')

    def step(self, state, action_chunk, images, runtime):
        p = self.config['params']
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
            return old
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
            runtime.finish(str(stop), outcome='terminated')
            return np.asarray(state['qpos'], dtype=np.float32).reshape(1, 14)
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
                return ActionChunk(new, ('qpos',) * len(new), transition=blend)
            new = blend.apply(old, new)
        self._record(cached_actions=len(new))
        return new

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
        params = self.config['params']
        horizon = backend.contract.horizon
        return {**metrics, **backend.monitor(), 'robot_type': self.embodiment, 'model': backend.service['model'][:512],
                'revision': backend.revision, 'horizon': horizon, 'task': self.task[:512],
                'pipelined': int(params['pipelined']), 'trunk_mode': params['trunk_mode'],
                'replan_every_actions': replan_interval(params, horizon)}


def monitor(context):
    return context.monitor()


def wants_observations(context):
    return bool(context.backend.contract.history)


def observe(context, state, images, config, *, runtime):
    if not context.stopped and not context.failed and config['params']['task'] == context.task:
        context.backend.contract.observe_history(images)


def resume_context(context):
    context.resume()


def switch_task(context, task):
    return {'params.task': text_field(task, 'task')}
