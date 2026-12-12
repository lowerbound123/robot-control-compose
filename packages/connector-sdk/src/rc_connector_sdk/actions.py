"""Shared finite, absolute dual-arm target validation."""
import numpy as np

ARMS = ('left', 'right')
REJECTION_CODES = ('unreachable', 'joint_limit', 'gripper_limit')


class TargetRejected(ValueError):
    """Only raise before writing ANY actuator. Never use for transport faults."""

    def __init__(self, code, arm, reason):
        if code not in REJECTION_CODES or arm not in ARMS or not reason:
            raise ValueError("invalid target rejection")
        super().__init__(reason)
        self.detail = dict(code=code, arm=arm)


def valid_rejection(response, targets):
    detail = response.get('rejection')
    return (response.get('success') is False and isinstance(detail, dict)
            and detail.get('code') in REJECTION_CODES and detail.get('arm') in tuple(targets)
            and isinstance(response.get('error'), str) and bool(response['error'])
            and response.get('events') == []
            and response.get('arms') == {arm: 'not_published' for arm in targets})


def validate_qpos(value):
    result = np.asarray(value, dtype=np.float64)
    if result.shape != (14,) or not np.isfinite(result).all():
        raise ValueError('qpos action must contain exactly 14 finite values')
    return result.copy()


def validate_arm_targets(targets):
    if not isinstance(targets, dict) or not targets or set(targets) - set(ARMS):
        raise ValueError('targets must select left and/or right')
    result = {}
    for arm, target in targets.items():
        if not isinstance(target, dict) or target.get('mode') not in ('qpos', 'epos'):
            raise ValueError('target mode must be qpos or epos')
        values = np.asarray(target.get('values'), dtype=float)
        if values.shape != (7,) or not np.isfinite(values).all():
            raise ValueError('arm target requires 7 finite values')
        result[arm] = {'mode': target['mode'], 'values': values.tolist()}
    return result


def arm_targets(values, mode='qpos'):
    values = validate_qpos(values)
    return validate_arm_targets({arm: {'mode': mode, 'values': values[i*7:i*7+7].tolist()}
                                 for i, arm in enumerate(ARMS)})
