"""Migrate the legacy policy configuration in this source's own environment."""
import copy
import math
import re
import json

from rc_policy_sdk.migrations import MigrationResult


GRIPPER_PARAM_RENAMES = {
    'gripper_threshold': 'gripper_upper_threshold',
    'gripper_high_value': 'gripper_upper_value',
    'gripper_low_threshold': 'gripper_lower_threshold',
    'gripper_low_value': 'gripper_lower_value',
}


def migrate_gripper_config(config):
    """Rename known field names and hints without rewriting arbitrary user values."""

    def rename_keys(values, names, location):
        renamed = {}
        for key, value in values.items():
            new = names.get(key, key)
            if new in renamed and json.dumps(renamed[new], sort_keys=True) != json.dumps(value, sort_keys=True):
                raise ValueError(f'{location}.{new}: conflicting old and new settings; resolve before migration')
            renamed[new] = value
        return renamed

    help_names = re.compile(r'\b(' + '|'.join(GRIPPER_PARAM_RENAMES) + r')\b')

    def rename_help(settings):
        if isinstance(settings, dict) and isinstance(settings.get('help'), str):
            settings['help'] = help_names.sub(lambda match: GRIPPER_PARAM_RENAMES[match[0]], settings['help'])

    result = copy.deepcopy(config)
    if 'params' in result:
        if not isinstance(result['params'], dict):
            raise ValueError('params must be an object')
        result['params'] = rename_keys(result['params'], GRIPPER_PARAM_RENAMES, 'params')
    names = {'params.' + old: 'params.' + new for old, new in GRIPPER_PARAM_RENAMES.items()}
    if isinstance(result.get('hot_reloadable'), list):
        paths = []
        for path in result['hot_reloadable']:
            new = names.get(path, path)
            if new not in names.values() or new not in paths:
                paths.append(new)
        result['hot_reloadable'] = paths
    hints = result.get('config_hints')
    if isinstance(hints, dict):
        rename_help(hints)
        if isinstance(hints.get('settings'), dict):
            for settings in hints['settings'].values():
                rename_help(settings)
            hints['settings'] = rename_keys(hints['settings'], names, 'config_hints.settings')
    return result


def merge_json(template, current, field='$'):
    if current is None:
        return None
    if isinstance(template, dict) != isinstance(current, dict):
        raise ValueError(f'{field}: object/scalar type conflict')
    if isinstance(template, dict):
        result = copy.deepcopy(current)
        for key, default in template.items():
            result[key] = (merge_json(default, current[key], f'{field}.{key}')
                           if key in current else copy.deepcopy(default))
        return result
    if template is not None:
        numeric = type(template) in (int, float) and type(current) in (int, float)
        if not numeric and type(template) is not type(current):
            raise ValueError(f'{field}: configuration type conflict')
    return copy.deepcopy(current)


def migrate_config(request):
    if (request.from_version, request.to_version) != (0, 1):
        raise ValueError('unsupported policy configuration migration')
    policy = request.documents.get('policy.yaml')
    if not isinstance(policy, dict) or not isinstance(policy.get('params'), dict) or policy.get('schema_version', 3) != 3:
        raise ValueError('unrecognized legacy policy configuration')
    template = copy.deepcopy(request.templates.get('policy.yaml', {}))
    prepared = migrate_gripper_config(policy)
    current_hints = prepared.get('config_hints', {}).get('settings', {})
    hints = template.get('config_hints', {}).get('settings', {})
    for name in ('gripper_upper_value', 'gripper_lower_value'):
        value = prepared['params'].get(name)
        if isinstance(value, str):
            if (not re.fullmatch(r'[+-](?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?', value)
                    or not math.isfinite(float(value)) or abs(float(value)) > 3.4028234663852886e38):
                raise ValueError(f'params.{name} must be a signed finite float32 decimal')
            template.setdefault('params', {})[name] = value
        key = 'params.' + name
        if key in current_hints and key in hints:
            for field in ('type', 'help'):
                if field in hints[key]:
                    current_hints[key][field] = copy.deepcopy(hints[key][field])
    hot = prepared.setdefault('hot_reloadable', [])
    if not isinstance(hot, list):
        raise ValueError('hot_reloadable must be a list')
    for key in ('params.task', *('params.' + key for key in GRIPPER_PARAM_RENAMES.values())):
        if key in template.get('hot_reloadable', []) and key not in hot:
            hot.append(key)
    return MigrationResult(request.to_version, {'policy.yaml': merge_json(template, prepared)})
