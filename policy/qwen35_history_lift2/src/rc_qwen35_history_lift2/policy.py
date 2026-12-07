"""Public class API: one owned object for online and direct execution."""
import copy
from pathlib import Path

import numpy as np
from rc_policy_sdk import BasePolicy, PolicyCapabilities
from rc_policy_sdk.actions import normalize_actions
from .runtime import HistoryPolicy as _Engine
import json
import shlex
from .configuration import GRIPPER_DEFAULTS, load_model_config, validate_manifest
from .settings import initial_settings, export_settings, configure_model, SNAPSHOT


def _configuration_value(raw):
    """This policy accepts JSON values and bare or single-quoted text."""
    try:
        return json.loads(raw)
    except ValueError:
        if raw.startswith("'"):
            words = shlex.split(raw)
            if len(words) != 1:
                raise ValueError("configuration value must be one quoted string")
            return words[0]
        if raw.startswith(('"', '[', '{')):
            raise ValueError("invalid JSON configuration value") from None
        return raw

class Qwen35HistoryLift2Policy(_Engine, BasePolicy):
    capabilities = PolicyCapabilities(configure=True, monitor=True, observe=True, resume=True, export_config=True)
    robot_type = 'arx_lift2'

    def __init__(self, *, backend=None, backend_factory=None):
        if backend is not None and backend_factory is not None:
            raise ValueError('choose backend or backend_factory, not both')
        self._provided_backend = backend
        self._backend_factory = backend_factory
        self._public_started = False
        self._public_closed = False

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

    def validate_config(self, candidate, *, policy_root):
        validate_manifest(candidate)
        initial_settings(candidate, Path(policy_root), self.robot_type)

    def initialize(self, config, *, services):
        self._begin_initialize(config, services)
        self.validate_config(config, policy_root=self.project_root)
        raw, model, model_file = initial_settings(config, self.project_root, self.robot_type)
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

    def configure(self, config, key, value, callback):
        """Validate a detached candidate; the SDK applies lifecycle work after return."""
        if key.startswith('model_config.'):
            return configure_model(self, config, key, _configuration_value(value), callback)
        allowed_params = {'model_config_path', 'task', *GRIPPER_DEFAULTS}
        execution_fields = {'mode', 'call_every_actions', 'control_mode', 'tui_command_workers'}
        section, separator, leaf = key.partition('.')
        if (not separator or (section == 'params' and leaf not in allowed_params)
                or (section == 'execution' and leaf not in execution_fields)
                or section not in ('params', 'execution')):
            raise ValueError(f"unsupported configuration key: {key}")
        candidate = copy.deepcopy(config)
        candidate.setdefault(section, {})[leaf] = _configuration_value(value)
        execution = candidate['execution']
        for field in ('call_every_actions', 'tui_command_workers'):
            count = execution.get(field, 4 if field == 'tui_command_workers' else 1)
            if type(count) is not int or count <= 0:
                raise ValueError(f'execution.{field} must be a positive integer')
        if execution.get('control_mode') not in ('qpos', 'epos', 'mixed'):
            raise ValueError('execution.control_mode must be qpos, epos or mixed')
        validate_manifest(candidate)
        if key == 'params.model_config_path':
            load_model_config(candidate['params']['model_config_path'], project_root=self.project_root, robot_type=self.robot_type)
            candidate['params'][SNAPSHOT] = None
        effect = ('reinitialize' if key in {'params.model_config_path', 'execution.control_mode',
                                         'execution.tui_command_workers'}
                  else 'reset' if key == 'params.task' else None)
        config[section] = candidate[section]
        if effect is not None:
            callback(effect)
