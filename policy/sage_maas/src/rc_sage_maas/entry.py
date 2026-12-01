"""Worker callbacks. Only RC installs, publishes and consumes action targets."""
import threading

import numpy as np
from rc_policy_sdk.actions import ActionChunk, normalize_actions

from .backend import EpisodeStopped, SageBackend
from .configuration import load_service, replan_interval, text_field, transition, validate_config


class SagePolicy:
    def __init__(self, config, root, embodiment):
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
        self._metrics = dict(pending=0, inference_count=0, cached_actions=0, context_state='ready')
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
            self._record(cached_actions=len(old))
            return old
        self._record(pending=1, last_submission_actions=runtime.consumed_actions)
        try:
            new = backend.infer(state['qpos'], images, self.task, p['inference_timeout_s'])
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
            self._record(pending=0)
        self.last_rows = len(new)
        with self._lock:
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
        backend = self.backend
        params = self.config['params']
        horizon = backend.contract.horizon
        return {**metrics, **backend.monitor(), 'robot_type': self.embodiment, 'model': backend.service['model'],
                'revision': backend.revision, 'horizon': horizon, 'task': self.task,
                'pipelined': params['pipelined'], 'trunk_mode': params['trunk_mode'],
                'replan_every_actions': replan_interval(params, horizon), 'last_chunk_rows': self.last_rows}


def monitor(context):
    return context.monitor()


def resume_context(context):
    context.resume()


def switch_task(context, task):
    return {'params.task': text_field(task, 'task')}
