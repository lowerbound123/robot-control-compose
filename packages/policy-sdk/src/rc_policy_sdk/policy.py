"""The class-only Policy Python API v2."""
from abc import ABC, abstractmethod
from contextlib import contextmanager
from dataclasses import dataclass
from .actions import normalize_actions
from .results import PolicyResult
from .services import UnsupportedCapabilityError


@dataclass(frozen=True)
class PolicyCapabilities:
    observe: bool = False
    monitor: bool = False
    configure: bool = False
    export_config: bool = False
    resume: bool = False

    def __post_init__(self):
        if any(type(value) is not bool for value in vars(self).values()):
            raise TypeError('policy capability flags must be boolean')


@contextmanager
def _initialization_scope(policy):
    """Only the lifecycle owner opens this scope, never a standalone preflight."""
    cache = {}
    policy._policy_initialization_cache = cache
    try:
        yield
    finally:
        cache.clear()
        del policy._policy_initialization_cache


class BasePolicy(ABC):
    API_VERSION = 2
    capabilities = PolicyCapabilities()

    def get_initialization_cache(self):
        """Scratch dictionary for this object's managed startup, otherwise None."""
        return getattr(self, '_policy_initialization_cache', None)

    def initialize(self, config, *, services):
        if getattr(self, '_policy_initialized', False) or getattr(self, '_policy_closed', False):
            raise RuntimeError('a policy object may only be initialized once')
        self.policy_config = config
        self.services = services
        self._policy_initialized = True

    @abstractmethod
    def step(self, state, action_chunk, images, *, call):
        raise NotImplementedError

    def reset(self):
        pass

    def resume(self):
        self.reset()

    def close(self):
        self._policy_closed = True

    def validate_config(self, candidate, *, policy_root):
        pass

    def wants_observations(self):
        return self.capabilities.observe

    def observe(self, state, images, *, call):
        raise UnsupportedCapabilityError('policy does not support observe')

    def monitor(self):
        raise UnsupportedCapabilityError('policy does not support monitor')

    def configure(self, candidate, key, raw_value, callback):
        raise UnsupportedCapabilityError('policy does not support configure')

    def export_config(self, config_snapshot):
        raise UnsupportedCapabilityError('policy does not support export_config')

    def make_result(self, raw_actions, control=None):
        return PolicyResult(normalize_actions(raw_actions,
            self.policy_config.get('execution', {}).get('control_mode', 'qpos')), control)
