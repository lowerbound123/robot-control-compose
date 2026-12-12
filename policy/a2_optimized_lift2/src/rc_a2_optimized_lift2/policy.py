"""Public class API: one owned object for online and direct execution."""
from pathlib import Path

import numpy as np
from rc_policy_sdk import BasePolicy, PolicyCapabilities
from rc_policy_sdk.actions import normalize_actions
from .a2.runtime import OptimizedPolicy as _Engine
from .a2.entry import load_a2_config, configure_a2
from .configuration import validate_manifest
from .settings import SNAPSHOT, initial_settings, export_settings


class A2OptimizedLift2Policy(_Engine, BasePolicy):
    capabilities = PolicyCapabilities(configure=True, monitor=True, observe=True, resume=True, export_config=True)
    robot_type = 'arx_lift2'
    default_gripper_upper_threshold = 2.5

    @staticmethod
    def _process(actions, upper_threshold=2.5, *, upper_value=4.9, lower_threshold=2.5, lower_value=0.0):
        from .gripper import process_grippers
        return process_grippers(actions, upper_threshold=upper_threshold, upper_value=upper_value,
                                lower_threshold=lower_threshold, lower_value=lower_value)

    def __init__(self, *, backend=None, backend_factory=None):
        if backend is not None and backend_factory is not None:
            raise ValueError('choose backend or backend_factory, not both')
        self._provided_backend = backend
        self._backend_factory = backend_factory
        self._public_started = False
        self._public_closed = False
        self._direct_startup_settings = None

    def _begin_initialize(self, config, services):
        if self._public_started or self._public_closed:
            raise RuntimeError('create a new policy object for initialization')
        self._public_started = True
        BasePolicy.initialize(self, config, services=services)
        self.project_root = services.policy_root

    def close(self):
        if self._public_closed:
            return
        self._public_closed = True
        if hasattr(self, '_executor'):
            _Engine.close(self)
        elif getattr(self, 'backend', None) is not None:
            self.backend.close()

    def _check_ready(self):
        if not self._public_started or self._public_closed or not hasattr(self, '_executor'):
            raise RuntimeError('policy is not initialized or has been closed')

    def _model_settings(self, candidate, policy_root):
        root = Path(policy_root)
        # Older v2 SDKs still work via the direct initialization path.
        get_cache = getattr(super(), 'get_initialization_cache', None)
        cache = get_cache() if get_cache is not None else None
        if cache is None:
            cache = self._direct_startup_settings
        if cache is None:
            return initial_settings(candidate, root, self.robot_type, load_a2_config)
        params = candidate['params']
        key = (initial_settings, root, self.robot_type, params['model_config_path'], params.get(SNAPSHOT))
        if key not in cache:
            cache[key] = initial_settings(candidate, root, self.robot_type, load_a2_config)
        return cache[key]

    def validate_config(self, candidate, *, policy_root):
        validate_manifest(candidate)
        self._model_settings(candidate, policy_root)

    def initialize(self, config, *, services):
        self._begin_initialize(config, services)
        self._direct_startup_settings = {}
        try:
            self.validate_config(config, policy_root=self.project_root)
            raw, model, model_file = self._model_settings(config, self.project_root)
        finally:
            self._direct_startup_settings = None
        self.backend = (self._backend_factory(model) if self._backend_factory is not None
                        else self._provided_backend)
        _Engine.__init__(self, model, policy_config=config, backend=self.backend,
                         project_root=self.project_root)
        self.model_config_snapshot = raw
        self.model_config_file = model_file

    def step(self, state, action_chunk, images, *, call):
        self._check_ready()
        incoming = normalize_actions(action_chunk, 'qpos', allow_empty=True)
        submissions = self._metrics['inference_count']
        raw = _Engine.step(self, state, incoming, images, runtime=call)
        if (self._metrics['inference_count'] == submissions and len(incoming.actions)
                and np.array_equal(raw, incoming.actions)):
            raw = incoming
        return self.make_result(raw)

    def observe(self, state, images, *, call):
        self._check_ready()
        return _Engine.observe(self, state, images, runtime=call)

    def export_config(self, config_snapshot):
        return export_settings(self, config_snapshot)

    def switch_model(self, path):
        return _Engine.switch_model(self, path, load_config=load_a2_config)

    def configure(self, candidate, key, raw_value, callback):
        return configure_a2(self, candidate, key, raw_value, callback, self.project_root, self.robot_type)
