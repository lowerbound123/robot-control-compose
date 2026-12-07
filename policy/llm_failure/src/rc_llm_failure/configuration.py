"""Cold settings for the independent failure detector."""
import copy
import json
import shlex
from pathlib import Path

from .provider_config import load_provider_config
from rc_policy_sdk.actions import CONTROL_MODES
from .decisions import DECISION_FIELDS
from .prompts import validate_prompt_fields


DEFAULT_PARAMS = {
    'check_every_steps': 60, 'history_size': 5,
    'image_max_side': 1024, 'jpeg_quality': 85,
    'provider_config_path': 'provider.yaml',
}


def validate_config(config):
    if config.get('execution', {}).get('control_mode') not in CONTROL_MODES:
        raise ValueError('llm_failure requires control_mode qpos, epos or mixed')
    if config.get('hot_reloadable'):
        raise ValueError('llm_failure settings are cold; reload after editing')
    supplied = config.get('params')
    if isinstance(supplied, dict) and {'task', 'prompt'}.intersection(supplied):
        raise ValueError('llm_failure task and prompt moved to the provider profile; '
                         'run policy/llm_failure/scripts/migrate_prompts.py')
    if not isinstance(supplied, dict) or set(supplied) - set(DEFAULT_PARAMS):
        raise ValueError('unknown llm_failure params')
    params = copy.deepcopy(DEFAULT_PARAMS)
    params.update(copy.deepcopy(supplied))
    for name, minimum, maximum in (('check_every_steps', 1, 10**9), ('history_size', 2, 16),
                                    ('image_max_side', 1, 4096), ('jpeg_quality', 1, 95)):
        if type(params[name]) is not int or not minimum <= params[name] <= maximum:
            raise ValueError(f'{name} must be an integer from {minimum} to {maximum}')
    return params


def load_provider(path, policy_root):
    fields = {'task', 'prompt', 'response_instructions', 'input_templates'}
    profile_fields = {'deepseek': fields, **{kind: fields | extra for kind, extra in DECISION_FIELDS.items()}}
    settings = load_provider_config(path, policy_root, dict.fromkeys(profile_fields, ()), extra_fields=profile_fields)
    validate_prompt_fields(settings, Path(policy_root) / path)
    return settings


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


def configure_candidate(config, key, value, callback, *, policy_root):
    """Validate a detached candidate; the SDK applies lifecycle work after return."""
    allowed_params = set(DEFAULT_PARAMS)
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
    validate_config(candidate)
    if key == 'params.provider_config_path':
        load_provider(candidate['params']['provider_config_path'], policy_root)
    effect = 'reinitialize' if section == 'params' or leaf in {'control_mode', 'tui_command_workers'} else None
    config.setdefault(section, {})[leaf] = candidate[section][leaf]
    if effect is not None:
        callback(effect)
