"""Transport-free lifecycle kernel shared by worker and offline session.

Call scheduling belongs to the adapter: the worker retains separate observation,
monitor and command executors; the offline adapter serializes its calls.
"""
import copy
from .catalog import validate_connector_switch_settings
from .configuration import ConfigureCallback, apply_candidate, same_config, validate_candidate
from .context import PolicyCall
from .image_data import PolicyImages
from .loader import validate_policy_class
from .policy import BasePolicy, _initialization_scope
from .results import validate_result
from .services import UnsupportedCapabilityError


class PolicySession:
    def __init__(self, factory, config, *, services, config_version=1, policy_root=None):
        self.factory = factory
        self.config = config
        self.services = services
        self.config_version = config_version
        self.policy_root = services.policy_root if policy_root is None else policy_root
        self.policy = None
        self.state = 'NEW'
        self._close_due = False

    def initialize(self):
        if self.state != 'NEW':
            raise RuntimeError('session may only initialize once')
        self.state = 'INITIALIZING'
        try:
            self.policy = self.factory()
            if not isinstance(self.policy, BasePolicy):
                raise TypeError('policy factory must return a BasePolicy instance')
            validate_policy_class(type(self.policy), require_no_args=False)
            if getattr(self.policy, '_policy_initialized', False) or getattr(self.policy, '_policy_closed', False):
                raise ValueError('policy factory must return a fresh uninitialized object')
            self._close_due = True
            from .commands import command_specs, resolve_handlers
            resolve_handlers(self.policy, command_specs(self.config)).clear()
            with _initialization_scope(self.policy):
                self.validate_config(self.config)
                result = self.policy.initialize(self.config, services=self.services)
            if result is not None:
                raise TypeError('initialize must return None, not a separate context')
            if (getattr(self.policy, 'policy_config', None) is not self.config
                    or getattr(self.policy, 'services', None) is not self.services):
                raise TypeError('initialize must call super().initialize and retain active config/services')
            self.state = 'READY'
            return self
        except BaseException:
            try:
                self.close()
            finally:
                self.state = 'FAILED'
            raise

    def _ready(self):
        if self.state != 'READY' or self.policy is None:
            raise RuntimeError('policy session is not READY: ' + self.state)

    def validate_config(self, candidate):
        if self.policy is None or self.state not in ('NEW', 'INITIALIZING', 'READY'):
            raise RuntimeError('no policy available to validate configuration')
        validate_connector_switch_settings(candidate)
        result = self.policy.validate_config(copy.deepcopy(candidate), policy_root=self.policy_root)
        if result is not None:
            raise TypeError('validate_config must return None')

    def _call(self, call, images):
        self._ready()
        if not isinstance(call, PolicyCall) or not isinstance(images, PolicyImages):
            raise TypeError('callbacks require PolicyCall and PolicyImages')
        if call.context_id != self.services.identity.context_id or call.config_version != self.config_version:
            raise ValueError('stale policy context or configuration version')

    def step(self, state, action_chunk, images, *, call):
        self._call(call, images)
        result = self.policy.step(state, action_chunk, images, call=call)
        self._call(call, images)
        return validate_result(result, self.config.get('execution', {}).get('control_mode', 'qpos'),
                               defer_action_transition=call.defer_action_transition)

    def observe(self, state, images, *, call):
        self._call(call, images)
        if not self.policy.capabilities.observe:
            raise UnsupportedCapabilityError('policy does not support observe')
        result = self.policy.observe(state, images, call=call)
        self._call(call, images)
        if result is not None:
            raise TypeError('observe must return None; control belongs to step results')

    def wants_observations(self):
        self._ready()
        if not self.policy.capabilities.observe:
            return False
        value = self.policy.wants_observations()
        if type(value) is not bool:
            raise TypeError('wants_observations must return bool')
        return value

    def reset(self):
        self._ready()
        try:
            if self.policy.reset() is not None:
                raise TypeError('reset must return None')
        except BaseException:
            self.state = 'FAILED'
            raise

    def resume(self):
        self._ready()
        try:
            callback = self.policy.resume if self.policy.capabilities.resume else self.policy.reset
            if callback() is not None:
                raise TypeError('resume/reset must return None')
        except BaseException:
            self.state = 'FAILED'
            raise

    def prepare_configure(self, key, raw_value):
        self._ready()
        if not self.policy.capabilities.configure:
            raise UnsupportedCapabilityError('policy does not support configure')
        before = copy.deepcopy(self.config)
        candidate, callback = copy.deepcopy(self.config), ConfigureCallback()
        try:
            result = self.policy.configure(candidate, key, raw_value, callback)
            if result is not None:
                raise TypeError('configure must return None')
        finally:
            callback.expire()
            if not same_config(before, self.config):
                self.state = 'FAILED'
                raise RuntimeError('configure illegally changed the active configuration')
        validate_candidate(self.config, candidate, callback.action)
        self.validate_config(candidate)
        return copy.deepcopy(candidate), callback.action

    def apply_config(self, candidate, *, config_version=None, effect=None):
        self._ready()
        validate_candidate(self.config, candidate, effect)
        self.validate_config(candidate)
        if effect == 'reinitialize':
            raise ValueError('reinitialize requires a new policy object and service binding')
        version = self.config_version + 1 if config_version is None else config_version
        if type(version) is not int or version <= self.config_version:
            raise ValueError('configuration version must increase')
        try:
            apply_candidate(self.config, candidate)
            if effect == 'reset':
                self.reset()
            self.config_version = version
            self.services.config_version = version
        except BaseException:
            self.state = 'FAILED'
            raise

    def close(self):
        if self.state == 'CLOSED':
            return
        self.state = 'CLOSING'
        try:
            if self._close_due:
                self._close_due = False
                try:
                    if self.policy.close() is not None:
                        raise TypeError('close must return None')
                finally:
                    self.policy._policy_closed = True
        except BaseException:
            self.state = 'FAILED'
            raise
        finally:
            self.policy = None
            try:
                self.services.close()
            except BaseException:
                self.state = 'FAILED'
                raise
            if self.state != 'FAILED':
                self.state = 'CLOSED'
