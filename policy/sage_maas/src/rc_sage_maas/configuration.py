"""Schema 3 runtime settings and the private per-source gateway profile."""
import copy
import json
import math
import shlex
from urllib.parse import urlsplit

import numpy as np

from rc_internvla_maas.configuration import resolve_config_path
from rc_policy_sdk.transitions import TrajectoryAddTransition


def positive(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def text_field(value, name):
    if not isinstance(value, str) or not value.strip() or not value.isprintable():
        raise ValueError(f'{name} must be nonempty text without control characters')
    return value


def load_service(path, root, instance, embodiment):
    path = resolve_config_path(path, root)
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise ValueError('cannot read the private Sage MaaS model profile') from exc
    keys = {'gateway', 'model', 'robot_id', 'api_key', 'gripper_closed', 'gripper_open', 'expected_control_hz'}
    if not isinstance(raw, dict) or set(raw) != keys:
        raise ValueError('invalid Sage MaaS profile fields; see model.json.example')
    service = raw.copy()
    for key in ('model', 'robot_id', 'api_key', 'gateway'):
        text_field(service[key], key)
    if service['model'] in ('.', '..'):
        raise ValueError('model must be a route ID')
    address = urlsplit(service.pop('gateway'))
    schemes = {'http': 'ws', 'https': 'wss', 'ws': 'ws', 'wss': 'wss'}
    if (address.scheme not in schemes or not address.hostname or address.port == 0 or address.username is not None
            or address.query or address.fragment or any(c.isspace() for c in raw['gateway'])):
        raise ValueError('gateway must be an HTTP(S) or WS(S) base address')
    service.update(address=address._replace(scheme=schemes[address.scheme]).geturl(),
                   robot_id=service['robot_id'].replace('{instance}', instance), embodiment=embodiment)
    if not positive(service['expected_control_hz']):
        raise ValueError('expected_control_hz must be positive and finite')
    for key in ('gripper_open', 'gripper_closed'):
        if type(service[key]) not in (int, float) or not abs(service[key]) <= float(np.finfo(np.float32).max):
            raise ValueError(f'{key} must be a finite device coordinate')
    if np.float32(service['gripper_closed']) == np.float32(service['gripper_open']):
        raise ValueError('gripper_open and gripper_closed must differ')
    return service


def switch_model(context, config_path):
    path = resolve_config_path(config_path, context.root)
    load_service(path, context.root, context.config['id'], context.embodiment)
    selected = path.relative_to(context.root) if path.is_relative_to(context.root) else path
    return {'params.model_config_path': str(selected)}


def transition(params):
    return TrajectoryAddTransition(**{key: params[key] for key in TrajectoryAddTransition.SETTINGS})


def replan_interval(params, horizon):
    value = params['replan_every_actions']
    if value is None:
        return (horizon + 1) // 2
    if value > horizon:
        raise ValueError('replan_every_actions exceeds the negotiated horizon')
    return value


def validate_config(config):
    p, execution = config['params'], config['execution']
    for key in ('model_config_path', 'task'):
        text_field(p[key], key)
    if execution['mode'] not in ('sync', 'async') or execution['control_mode'] != 'qpos':
        raise ValueError('Sage MaaS requires sync/async and qpos')
    for key in ('call_every_actions', 'tui_command_workers'):
        value = execution.get(key, 1)
        if type(value) is not int or value < 1:
            raise ValueError(f'{key} must be a positive integer')
    x = p['replan_every_actions']
    if x is not None and (type(x) is not int or x < 1):
        raise ValueError('replan_every_actions must be null or a positive integer')
    if type(p['pipelined']) is not bool or p['trunk_mode'] not in ('close', 'tail'):
        raise ValueError('pipelined must be boolean; trunk_mode must be close or tail')
    for key in ('connect_timeout_s', 'inference_timeout_s', 'exponential_factor', 'exponential_smoothing'):
        if not positive(p[key]):
            raise ValueError(f'{key} must be positive and finite')
    transition(p)


def configure(context, config, key, value, callback):
    scope, _, leaf = key.partition('.')
    allowed = {'task', 'model_config_path', 'connect_timeout_s', 'inference_timeout_s',
               'replan_every_actions', 'pipelined', *TrajectoryAddTransition.SETTINGS}
    if not ((scope == 'params' and leaf in allowed) or (scope == 'execution' and leaf in
            ('control_mode', 'mode', 'call_every_actions', 'tui_command_workers'))):
        raise ValueError(f'unsupported setting {key}')
    try:
        parsed = json.loads(value)
    except ValueError:
        if value.startswith(('"', '[', '{')):
            raise ValueError('invalid JSON setting') from None
        if value.startswith("'"):
            parsed, = shlex.split(value)
        else:
            parsed = value
    candidate = copy.deepcopy(config)
    candidate[scope][leaf] = parsed
    validate_config(candidate)
    if leaf == 'model_config_path':
        load_service(parsed, context.root, config['id'], context.embodiment)
    if leaf == 'replan_every_actions':
        replan_interval(candidate['params'], context.backend.contract.horizon)
    config[scope][leaf] = parsed
    if leaf in ('model_config_path', 'connect_timeout_s', 'control_mode', 'tui_command_workers'):
        callback('reinitialize')
    elif leaf in ('task', 'replan_every_actions', 'trunk_smoothing', 'max_smoothing_steps',
                  'exponential_factor', 'exponential_smoothing'):
        callback('reset')
