"""Migrate the legacy policy configuration in this source's own environment."""
import copy
import math
import re

from rc_policy_sdk.migrations import MigrationResult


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
    prepared = copy.deepcopy(policy)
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
    return MigrationResult(request.to_version, {'policy.yaml': merge_json(template, prepared)})
