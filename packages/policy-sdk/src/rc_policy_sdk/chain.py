"""Compose independent policy objects inside one process."""
from contextlib import ExitStack, contextmanager
from dataclasses import replace
import copy
from .configuration import same_config
from .loader import validate_policy_class
from .policy import BasePolicy, PolicyCapabilities, _initialization_scope
from .results import PolicyResult, merge_control, validate_result


_CHAIN_PREFLIGHT = object()


@contextmanager
def _stage_call(index, operation):
    try:
        yield
    except Exception as exc:
        raise RuntimeError(f'policy chain stage {index + 1} {operation}: {exc}') from exc


def _raise_errors(errors):
    if errors:
        for error in errors:
            if not isinstance(error, Exception):
                raise error
        raise RuntimeError('; '.join(str(error) for error in errors)) from errors[0]


class PolicyChain(BasePolicy):
    capabilities = PolicyCapabilities(observe=True, resume=True)

    def __init__(self, stages):
        self.stages = tuple(stages)
        if not self.stages or any(not callable(stage) for stage in self.stages):
            raise ValueError('PolicyChain requires policy classes or fresh-object factories')
        self.children = []
        self._closed = False
        self._validation_objects = []

    def _new(self, factory, existing):
        child = factory()
        if not isinstance(child, BasePolicy) or any(child is item for item in existing):
            raise ValueError('each chain occurrence must create an independent BasePolicy')
        validate_policy_class(type(child), require_no_args=False)
        if getattr(child, '_policy_initialized', False) or getattr(child, '_policy_closed', False):
            raise ValueError('chain factories must return fresh uninitialized objects')
        return child

    def validate_config(self, candidate, *, policy_root):
        children = self.children
        if not children:
            children = []
            for index, factory in enumerate(self.stages):
                with _stage_call(index, 'construct validation object'):
                    children.append(self._new(factory, children))
        for index, child in enumerate(children):
            with _stage_call(index, 'validate_config'):
                if child.validate_config(copy.deepcopy(candidate), policy_root=policy_root) is not None:
                    raise TypeError('validate_config must return None')
        if not self.children:
            self._validation_objects = children
            cache = self.get_initialization_cache()
            if cache is not None:
                cache[_CHAIN_PREFLIGHT] = (policy_root, copy.deepcopy(candidate))
        # NEW validation objects own no resources; never close injected backends.

    def initialize(self, config, *, services):
        checked = (self.get_initialization_cache() or {}).get(_CHAIN_PREFLIGHT)
        if checked is None or checked[0] != services.policy_root or not same_config(checked[1], config):
            self.validate_config(config, policy_root=services.policy_root)
        super().initialize(config, services=services)
        pending = []
        for index, factory in enumerate(self.stages):
            with _stage_call(index, 'construct'):
                pending.append(self._new(factory, [*self._validation_objects, *pending]))
        try:
            with ExitStack() as startup:
                for index, child in enumerate(pending):
                    with _stage_call(index, 'validate_config'):
                        startup.enter_context(_initialization_scope(child))
                        if child.validate_config(copy.deepcopy(config), policy_root=services.policy_root) is not None:
                            raise TypeError('validate_config must return None')
                self._validation_objects.clear()
                for index, child in enumerate(pending):
                    with _stage_call(index, 'initialize'):
                        self.children.append(child)
                        if child.initialize(config, services=services) is not None:
                            raise TypeError('initialize must return None')
                        if child.policy_config is not config or child.services is not services:
                            raise TypeError('child must retain active configuration and services')
        except BaseException as failure:
            if not self.children:
                raise
            try:
                self.close()
            except Exception as cleanup:
                if isinstance(failure, Exception):
                    raise RuntimeError(f'{failure}; rollback failed: {cleanup}') from failure
            raise

    def step(self, state, action_chunk, images, *, call):
        control = None
        if self._closed or not self.children:
            raise RuntimeError('chain is not initialized')
        for index, child in enumerate(self.children):
            local = replace(call, defer_action_transition=call.defer_action_transition and index == len(self.children) - 1)
            with _stage_call(index, 'step'):
                result = validate_result(child.step(state, action_chunk, images, call=local),
                    self.policy_config.get('execution', {}).get('control_mode', 'qpos'),
                    defer_action_transition=local.defer_action_transition)
                action_chunk = result.chunk
                control = merge_control(control, result.control)
        return PolicyResult(action_chunk, control)

    def _observes(self, child):
        if not child.capabilities.observe:
            return False
        result = child.wants_observations()
        if type(result) is not bool:
            raise TypeError('wants_observations must return bool')
        return result

    def wants_observations(self):
        return any([self._observes(child) for child in self.children])

    def observe(self, state, images, *, call):
        for index, child in enumerate(self.children):
            if self._observes(child):
                with _stage_call(index, 'observe'):
                    if child.observe(state, images, call=replace(call)) is not None:
                        raise TypeError('observe must return None')

    def _callbacks(self, operation):
        errors = []
        for index, child in enumerate(self.children):
            try:
                with _stage_call(index, operation):
                    callback = child.resume if operation == 'resume' and child.capabilities.resume else child.reset
                    if callback() is not None:
                        raise TypeError(operation + ' must return None')
            except BaseException as exc:
                errors.append(exc)
        _raise_errors(errors)

    def reset(self):
        self._callbacks('reset')

    def resume(self):
        self._callbacks('resume')

    def close(self):
        if self._closed:
            return
        self._closed = True
        self._validation_objects.clear()
        errors = []
        children, self.children = self.children, []
        for index, child in reversed(list(enumerate(children))):
            try:
                with _stage_call(index, 'close'):
                    if child.close() is not None:
                        raise TypeError('close must return None')
            except BaseException as exc:
                errors.append(exc)
            finally:
                child._policy_closed = True
        super().close()
        _raise_errors(errors)
