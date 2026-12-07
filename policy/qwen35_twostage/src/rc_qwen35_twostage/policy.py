"""Public class API: one owned object for online and direct execution."""
import copy
from pathlib import Path

import numpy as np
from rc_policy_sdk import BasePolicy, PolicyCapabilities
from rc_policy_sdk.actions import normalize_actions
from .runtime import AsyncQwenPolicy as _Engine
import json
import shlex
from .configuration import load_model_config, validate_manifest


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

class Qwen35TwoStagePolicy(_Engine, BasePolicy):
    capabilities = PolicyCapabilities(configure=True)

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
        load_model_config(candidate["params"]["model_config_path"], project_root=Path(policy_root), workflow='two_stage')

    def initialize(self, config, *, services):
        self._begin_initialize(config, services)
        self.validate_config(config, policy_root=self.project_root)
        model = load_model_config(config["params"]["model_config_path"], project_root=self.project_root, workflow='two_stage')
        self.backend = (self._backend_factory(model) if self._backend_factory is not None
                        else self._provided_backend)
        _Engine.__init__(self, model, policy_config=config, backend=self.backend,
                         project_root=self.project_root)

    def step(self, state, action_chunk, images, *, call):
        self._check_ready()
        incoming = normalize_actions(action_chunk, 'qpos', allow_empty=True)
        raw = _Engine.step(self, state, incoming.actions, images, runtime=call)
        if len(incoming.actions) and np.shares_memory(raw, incoming.actions):
            raw = incoming
        return self.make_result(raw)

    def configure(self, config, key, value, callback):
        """Validate a detached candidate; the SDK applies lifecycle work after return."""
        allowed_params = {'model_config_path', 'task'}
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
            load_model_config(candidate['params']['model_config_path'], project_root=self.project_root, workflow='two_stage')
        effect = ('reinitialize' if key in {'params.model_config_path', 'execution.control_mode',
                                         'execution.tui_command_workers'}
                  else 'reset' if key == 'params.task' else None)
        config.setdefault(section, {})[leaf] = candidate[section][leaf]
        if effect is not None:
            callback(effect)
