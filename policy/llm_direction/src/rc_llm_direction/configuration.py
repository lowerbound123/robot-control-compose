"""Cold manifest settings and supported provider profiles for direction decisions."""
import copy
import json
import shlex
import math

from .provider_config import load_provider_config


DEFAULT_PROMPT = (
    '根据当前头部、左腕、右腕三路图像和任务，选择左右手下一步动作。'
    '每只手只选一个动作，使用小步移动；无需动作时选择 noop。'
    '仅在图像明确表明任务已经完成时报告 done。'
)
DEFAULT_PARAMS = {
    'task': '', 'prompt': DEFAULT_PROMPT,
    'request_when_remaining': 0, 'chunk_size': 30,
    'translation_m': .05, 'rotation_rad': .1, 'gripper_open': -3.4, 'gripper_close': 0.,
    'image_max_side': 1024, 'jpeg_quality': 85,
    'provider_config_path': 'provider.yaml',
}


def _number(value, name, *, positive=False):
    if (type(value) not in (int, float) or not math.isfinite(value)
            or (positive and value <= 0)):
        raise ValueError(f'{name} must be a finite' + (' positive number' if positive else ' number'))


def validate_config(config):
    if config.get('execution', {}).get('control_mode') != 'epos':
        raise ValueError('llm_direction requires control_mode epos')
    if config.get('hot_reloadable'):
        raise ValueError('llm_direction settings are cold; reload after editing')
    supplied = config.get('params')
    if not isinstance(supplied, dict) or set(supplied) - set(DEFAULT_PARAMS):
        raise ValueError('unknown llm_direction params')
    params = copy.deepcopy(DEFAULT_PARAMS)
    params.update(copy.deepcopy(supplied))
    for name in ('task', 'prompt'):
        if not isinstance(params[name], str) or not params[name].strip():
            raise ValueError(f'{name} must be a nonempty string')
    for name, minimum, maximum in (('chunk_size', 1, 4096), ('request_when_remaining', 0, 4095),
                                    ('image_max_side', 1, 4096), ('jpeg_quality', 1, 95)):
        if type(params[name]) is not int or not minimum <= params[name] <= maximum:
            raise ValueError(f'{name} must be an integer from {minimum} to {maximum}')
    if params['request_when_remaining'] >= params['chunk_size']:
        raise ValueError('request_when_remaining must be smaller than chunk_size')
    for name in ('translation_m', 'rotation_rad', 'gripper_open', 'gripper_close'):
        _number(params[name], name, positive=name in ('translation_m', 'rotation_rad'))
    return params


def load_provider(path, policy_root):
    formats = {'deepseek': ('json_object',), 'openai': ('json_schema',),
               'openai_decisions': ('choice',), 'openai_compatible': ('json_schema', 'json_object', 'text')}
    return load_provider_config(path, policy_root, formats)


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
