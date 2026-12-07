"""Manifest-owned settings. Config proposals have no socket or context side effects."""
import copy
import json
import math
import shlex
from urllib.parse import urlsplit

from rc_policy_sdk.transitions import TrajectoryAddTransition
from .gripper import parse_gripper_value

ROBOTS = {'arx_acone': (-.8, .04, None, 0.), 'arx_lift2': (2.5, 4.9, 2.5, 0.)}
GRIPPER_KEYS = ('upper_threshold', 'upper_value', 'lower_threshold', 'lower_value')
TRANSITION_KEYS = TrajectoryAddTransition.SETTINGS
DEFAULTS = {
    'service_url': 'ws://host.docker.internal:8765/v1/a2', 'robot_type': 'arx_acone',
    'task': 'Use both grippers to untangle the intertwined black and white cables and separate them from each other. Speed: slow',
    'jpeg_quality': 85, 'history_enabled': True, 'replan_every_actions': 25,
    'connect_timeout_s': 30., 'inference_timeout_s': 60., 'pipelined': False,
    'trunk_mode': 'tail', 'trunk_smoothing': True, 'max_smoothing_steps': -1,
    'exponential_factor': 5., 'exponential_smoothing': .25,
}
GRIPPER_PARAMS = {'gripper_' + key for key in GRIPPER_KEYS}


def gripper_rules(params):
    defaults = ROBOTS[params['robot_type']]
    return {key: params.get('gripper_' + key, default)
            for key, default in zip(GRIPPER_KEYS, defaults)}


def transition(params):
    return TrajectoryAddTransition(**{key: params[key] for key in TRANSITION_KEYS})


def number(value):
    return type(value) in (float, int) and math.isfinite(value)


def validate_config(config):
    supplied = config['params']
    if set(supplied) - (DEFAULTS.keys() | GRIPPER_PARAMS):
        raise ValueError('unknown A2 MaaS params')
    p = DEFAULTS | supplied
    execution = config['execution']
    if execution.get('mode') not in ('sync', 'async') or execution.get('control_mode') != 'qpos':
        raise ValueError('A2 requires sync/async execution and qpos control')
    for name in ('call_every_actions', 'tui_command_workers'):
        value = execution.get(name, 1)
        if type(value) is not int or value <= 0:
            raise ValueError(f'execution.{name} must be a positive integer')
    if not isinstance(p['robot_type'], str) or p['robot_type'] not in ROBOTS:
        raise ValueError('params.robot_type must be arx_acone or arx_lift2')
    if not isinstance(p['task'], str) or not p['task'].strip():
        raise ValueError('params.task must be nonempty text')
    url = p['service_url']
    if not isinstance(url, str) or any(char.isspace() or ord(char) < 32 for char in url):
        raise ValueError('params.service_url must be a WebSocket URL')
    parsed = urlsplit(url)
    if (parsed.scheme not in ('ws', 'wss') or not parsed.hostname or parsed.port == 0
            or parsed.username is not None or parsed.query or parsed.fragment or parsed.path != '/v1/a2'):
        raise ValueError('params.service_url must be a ws/wss URL ending in /v1/a2')
    for key, limit in (('jpeg_quality', 100), ('replan_every_actions', 50)):
        if type(p[key]) is not int or not 1 <= p[key] <= limit:
            raise ValueError(f'params.{key} must be an integer in [1,{limit}]')
    for key in ('pipelined', 'history_enabled'):
        if type(p[key]) is not bool:
            raise ValueError(f'params.{key} must be a boolean')
    for key in ('inference_timeout_s', 'connect_timeout_s', 'exponential_factor', 'exponential_smoothing'):
        if not number(p[key]) or p[key] <= 0:
            raise ValueError(f'params.{key} must be positive and finite')
    if p['trunk_mode'] not in ('close', 'tail'):
        raise ValueError('params.trunk_mode must be close or tail')
    transition(p)
    for key, value in gripper_rules(p).items():
        if key.endswith('_value'):
            parse_gripper_value(value, 'params.gripper_' + key)
        elif not (key == 'lower_threshold' and value is None) and not number(value):
            raise ValueError('invalid params.gripper_' + key)


def configure_candidate(config, key, value, callback):
    section, _, leaf = key.partition('.')
    if not ((section == 'params' and leaf in DEFAULTS.keys() | GRIPPER_PARAMS)
            or (section == 'execution' and leaf in ('mode', 'control_mode', 'call_every_actions', 'tui_command_workers'))):
        raise ValueError('unsupported configuration key: ' + key)
    try:
        parsed = json.loads(value)
    except ValueError:
        if value.startswith(('"', '[', '{')):
            raise ValueError('invalid JSON configuration value') from None
        if value.startswith("'"):
            words = shlex.split(value)
            if len(words) != 1:
                raise ValueError('configuration value requires one quoted string')
            parsed = words[0]
        else:
            parsed = value
    candidate = copy.deepcopy(config)
    if section == 'params' and leaf in GRIPPER_PARAMS and parsed == 'auto':
        candidate[section].pop(leaf, None)
    else:
        candidate[section][leaf] = parsed
    validate_config(candidate)
    config[section] = candidate[section]
    if key in ('params.robot_type', 'params.service_url', 'params.connect_timeout_s',
               'execution.control_mode', 'execution.tui_command_workers'):
        callback('reinitialize')
    elif key in ('params.task', 'params.history_enabled', 'params.jpeg_quality', 'params.replan_every_actions',
                 'params.trunk_smoothing', 'params.max_smoothing_steps', 'params.exponential_factor',
                 'params.exponential_smoothing'):
        callback('reset')
