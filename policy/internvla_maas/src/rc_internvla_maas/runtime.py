"""Qwen single processing over the SDK scheduler and a cancellable MaaS backend."""
from time import monotonic

import numpy as np
from rc_policy_sdk.async_chunks import AsyncChunkPolicy
from rc_policy_sdk import BasePolicy, PolicyCapabilities
from rc_policy_sdk.actions import normalize_actions

from .configuration import configure_candidate, load_model_config, resolve_config_path, validate_manifest
from .metrics import StageTimings


class InternVLAPolicy(AsyncChunkPolicy, BasePolicy):
    capabilities = PolicyCapabilities(monitor=True, configure=True)

    def __init__(self, *, backend_factory=None):
        self._backend_factory = backend_factory
        self.backend = self._executor = None
        self.pending = None
        self._closed = False

    def validate_config(self, candidate, *, policy_root):
        validate_manifest(candidate)
        load_model_config(candidate['params']['model_config_path'], project_root=policy_root)

    def initialize(self, config, *, services):
        BasePolicy.initialize(self, config, services=services)
        validate_manifest(config)
        self.project_root = services.policy_root
        self.model_config = load_model_config(config['params']['model_config_path'], project_root=self.project_root)
        self._timings = StageTimings(
            ('snapshot_submit', 'predict', 'result_ready_wait', 'collect', 'postprocess', 'callback'))
        factory = self._backend_factory
        if factory is None:
            from .backend import MaasBackend
            factory = MaasBackend
        self.backend = factory(self.model_config)
        super().__init__(self.backend, instruction=self.model_config['runtime']['instruction'],
                         chunk_size=50, request_when_remaining=30,
                         inference_timeout_s=self.model_config['execution']['inference_timeout_s'])

    def _launch(self, state, images, runtime):
        with self._timings.measure('snapshot_submit'):
            return super()._launch(state, images, runtime)

    def _predict(self, qpos, images, instruction):
        with self._timings.measure('predict'):
            return super()._predict(qpos, images, instruction)

    def _collect(self, runtime):
        future, started = self.pending, monotonic()
        try:
            with self._timings.measure('collect'):
                return super()._collect(runtime)
        finally:
            if future.done() and not future.cancelled() and future.exception() is None:
                _, completed = future.result()
                self._timings.record('result_ready_wait', max(0., started - completed) * 1000.)

    def _process(self, actions):
        with self._timings.measure('postprocess'):
            result = actions.copy()
            if self.model_config['actions']['gripper_compensation']:
                for index in (6, 13):
                    column = result[:, index]
                    column[column > -2.0] += np.float32(.15)
            return result

    def monitor(self):
        return {**self.backend.monitor(), **self._timings.snapshot()}

    def step(self, state, action_chunk, images, *, call):
        with self._timings.measure('callback'):
            try:
                self.backend.check_health()
                incoming = normalize_actions(action_chunk, 'qpos', allow_empty=True)
                output = super().step(state, incoming.actions, images, runtime=call)
                return self.make_result(incoming if np.shares_memory(output, incoming.actions) else output)
            except Exception as error:
                self._failure = error
                raise

    def reset(self):
        if self._failure is not None:
            raise self._failure
        self.backend.check_health()
        self.backend.abort()
        super().reset()

    def close(self):
        BasePolicy.close(self)
        if self._closed:
            return
        if self._executor is None:
            self._closed = True
            if self.backend is not None:
                self.backend.close()
            return
        try:
            self.backend.abort()
        finally:
            super().close()

    def switch_model(self, config_path):
        path = resolve_config_path(config_path, self.project_root)
        load_model_config(path, project_root=self.project_root)
        return {'params.model_config_path': str(path)}

    def configure(self, candidate, key, raw_value, callback):
        configure_candidate(candidate, key, raw_value, callback, policy_root=self.services.policy_root)
