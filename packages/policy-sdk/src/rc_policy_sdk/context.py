"""Immutable per-call data, independent of hosts and transports."""
from collections.abc import Mapping
from dataclasses import dataclass, field
import math
from types import MappingProxyType


def freeze(value):
    if value is None or type(value) in (str, bool, int):
        return value
    if type(value) is float and math.isfinite(value):
        return value
    if isinstance(value, Mapping) and all(type(key) is str for key in value):
        return MappingProxyType({key: freeze(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(freeze(item) for item in value)
    raise ValueError('call metadata must contain finite JSON values')


@dataclass(frozen=True)
class PolicyIdentity:
    source_id: str
    instance_id: str
    context_id: str

    def __post_init__(self):
        if any(type(value) is not str or not value for value in vars(self).values()):
            raise ValueError('policy identity fields must be nonempty strings')


@dataclass(frozen=True)
class PolicyCall:
    observation_id: str
    consumed_actions: int
    control_epoch: int
    config_version: int
    context_id: str
    action_stats: Mapping = field(default_factory=dict)
    defer_action_transition: bool = False
    performance: object = None

    def __post_init__(self):
        for key in ('observation_id', 'context_id'):
            if type(getattr(self, key)) is not str or not getattr(self, key):
                raise ValueError(key + ' must be a nonempty string')
        for key in ('consumed_actions', 'control_epoch', 'config_version'):
            value = getattr(self, key)
            if type(value) is not int or value < (1 if key == 'config_version' else 0):
                raise ValueError(key + ' must be a valid nonnegative integer')
        if type(self.defer_action_transition) is not bool or not isinstance(self.action_stats, Mapping):
            raise ValueError('invalid call metadata')
        object.__setattr__(self, 'action_stats', freeze(self.action_stats))
