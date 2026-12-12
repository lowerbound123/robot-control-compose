"""Reusable checks for source-owned direct contracts. No online dependencies."""
import copy
from types import SimpleNamespace

import numpy as np

from .actions import ActionChunk, normalize_actions
from .context import PolicyCall
from .image_data import PolicyImages
from .offline import LocalPolicyServices, OfflinePolicySession
from .policy import BasePolicy
from .results import FinishRequest, PauseRequest, PolicyResult
from .testing import load_case


def initialize_policy(policy, config, *, source_id, policy_root):
    services = LocalPolicyServices(source_id=source_id, instance_id=config.get('id', source_id),
                                   policy_root=policy_root)
    try:
        policy.initialize(config, services=services)
    except BaseException:
        try:
            policy.close()
        finally:
            services.close()
        raise
    return policy


def policy_call(policy, metadata=None):
    metadata = metadata or SimpleNamespace()
    return PolicyCall(observation_id=getattr(metadata, 'observation_id', 'test-observation'),
                      consumed_actions=getattr(metadata, 'consumed_actions', 0),
                      control_epoch=getattr(metadata, 'control_epoch', 1),
                      config_version=getattr(metadata, 'config_version', 1),
                      context_id=policy.services.identity.context_id,
                      action_stats=getattr(metadata, 'action_stats', {}),
                      defer_action_transition=getattr(metadata, 'defer_action_transition', False))


def policy_images(frames):
    if isinstance(frames, PolicyImages):
        return frames
    # Older low-level transport fixtures may attach explicit capture descriptors.
    # Default test frames have a fixed synthetic capture time, never wall time.
    descriptors = getattr(frames, 'descriptors', {})
    timestamps = {name: descriptors.get(name, {}).get('timestamp', 1.) for name in frames}
    return PolicyImages.from_arrays(frames, timestamps=timestamps)


def step_actions(policy, state, action_chunk, images, metadata=None):
    result = policy.step(state, action_chunk, policy_images(images), call=policy_call(policy, metadata))
    assert isinstance(result, PolicyResult)
    assert not result.chunk.actions.flags.writeable
    if isinstance(result.control, PauseRequest):
        metadata.pause(result.control.reason)
    elif isinstance(result.control, FinishRequest):
        metadata.finish(result.control.message, outcome=result.control.outcome)
    chunk = result.chunk
    if chunk.transition is not None or chunk.clipped is not None:
        return chunk
    mode = policy.policy_config['execution']['control_mode']
    return chunk.payload() if mode == 'mixed' else chunk.actions


def assert_action_equal(actual, expected):
    left, right = normalize_actions(actual), normalize_actions(expected)
    np.testing.assert_array_equal(left.actions, right.actions)
    assert left.modes == right.modes
    if right.clipped is not None:
        np.testing.assert_array_equal(left.clipped, right.clipped)
    assert left.transition == right.transition


def _call(services, consumed=0, epoch=1):
    return PolicyCall(observation_id=f"frame-{consumed}", consumed_actions=consumed,
                      control_epoch=epoch, config_version=1,
                      context_id=services.identity.context_id)


def _frames():
    return PolicyImages.from_arrays(
        {name: np.zeros((8, 12, 3), np.uint8) for name in ('head', 'left_wrist', 'right_wrist')},
        timestamps={name: 0.0 for name in ('head', 'left_wrist', 'right_wrist')})


class DirectPolicyChecks:
    """Subclass with the source root in the independently copied bundle."""

    def build(self, tmp_path):
        return load_case(self.root, tmp_path)[1]

    def test_public_class_direct_numpy_call_outside_source(self, tmp_path, monkeypatch):
        case = self.build(tmp_path)
        config = copy.deepcopy(case.config)
        policy = case.factory()
        assert isinstance(policy, BasePolicy)
        assert policy.API_VERSION == 2
        services = LocalPolicyServices(source_id=self.root.name, instance_id=config['id'], policy_root=self.root)
        # A source asset path must come from services, never the current working directory.
        monkeypatch.chdir(tmp_path)
        arrays = {name: np.array(frame, copy=True) for name, frame in case.images.items()}
        images = PolicyImages.from_arrays(arrays, timestamps={name: 1.25 for name in arrays})
        originals = {name: frame.copy() for name, frame in images.items()}
        try:
            policy.validate_config(config, policy_root=self.root)
            assert policy.initialize(config, services=services) is None
            assert policy.policy_config is config and policy.services is services
            result = policy.step(case.state, case.action_chunk, images, call=_call(services))
            assert isinstance(result, PolicyResult) and result.control is None
            assert not result.chunk.actions.flags.writeable
            case.expected_result(result)
            if policy.capabilities.monitor:
                snapshot = policy.monitor()
                assert isinstance(snapshot, dict)
                assert all(isinstance(key, str) and type(value) in (str, int, float, bool)
                           for key, value in snapshot.items())
            if policy.capabilities.observe and policy.wants_observations():
                assert policy.observe(case.state, images, call=_call(services)) is None
            if policy.capabilities.configure:
                candidate, effects = copy.deepcopy(config), []
                policy.configure(candidate, 'execution.call_every_actions', '2', effects.append)
                assert candidate['execution']['call_every_actions'] == 2
                assert config == case.config and effects == []
            for name in images:
                assert not images[name].flags.writeable
                np.testing.assert_array_equal(images[name], originals[name])
            policy.reset()
            if policy.capabilities.resume:
                policy.resume()
        finally:
            try:
                policy.close()
                policy.close()
            finally:
                services.close()
        if case.after_release:
            case.after_release()

    def test_two_direct_instances_have_independent_resources(self, tmp_path):
        cases, policies, bindings = [], [], []
        try:
            for i in range(2):
                directory = tmp_path / str(i)
                directory.mkdir()
                case = self.build(directory)
                services = LocalPolicyServices(source_id=self.root.name, instance_id=f'{self.root.name}-{i}', policy_root=self.root)
                policy = case.factory()
                cases.append(case)
                policies.append(policy)
                bindings.append(services)
                policy.initialize(copy.deepcopy(case.config), services=services)
            assert policies[0] is not policies[1]
            assert policies[0].policy_config is not policies[1].policy_config
            policies[0].close()
            bindings[0].close()
            result = policies[1].step(cases[1].state, cases[1].action_chunk, cases[1].images, call=_call(bindings[1]))
            cases[1].expected_result(result)
        finally:
            for policy in policies:
                policy.close()
            for services in bindings:
                services.close()

    def test_initialize_failure_closes_resources_and_revokes_binding(self, tmp_path):
        import pytest
        case = self.build(tmp_path)
        template = case.factory()
        injected = {}
        for parameter, field in [('backend_factory', '_backend_factory'), ('session_factory', '_session_factory'),
                                 ('provider_factory', '_provider_factory'), ('provider_settings', '_settings_override')]:
            if hasattr(template, field):
                injected[parameter] = getattr(template, field)
        bindings = []

        class InitializationFails(type(template)):
            def initialize(self, config, *, services):
                super().initialize(config, services=services)
                bindings.append(services)
                raise RuntimeError('injected initialization failure after resources were acquired')

        with pytest.raises(RuntimeError, match='injected initialization failure'):
            OfflinePolicySession(lambda: InitializationFails(**injected), config=case.config,
                                 source_id=self.root.name, policy_root=self.root)
        if case.after_release:
            case.after_release()
        assert len(bindings) == 1
        with pytest.raises(RuntimeError, match='closed'):
            bindings[0].globals.snapshot()

    def test_close_before_initialize_is_terminal(self, tmp_path):
        import pytest
        case = self.build(tmp_path)
        policy = case.factory()
        services = LocalPolicyServices(source_id=self.root.name, instance_id=case.config['id'], policy_root=self.root)
        policy.close()
        policy.close()
        try:
            with pytest.raises(RuntimeError, match='initialized once'):
                policy.initialize(case.config, services=services)
        finally:
            services.close()

    def test_cached_chunk_preserves_clipping_annotations(self, tmp_path):
        case = self.build(tmp_path)
        policy = case.factory()
        services = LocalPolicyServices(source_id=self.root.name, instance_id=case.config['id'], policy_root=self.root)
        try:
            policy.initialize(case.config, services=services)
            first = policy.step(case.state, case.action_chunk, case.images, call=_call(services))
            clipped = np.zeros(first.chunk.actions.shape, dtype=bool)
            clipped[0, 0] = True
            marked = ActionChunk(first.chunk.actions, first.chunk.modes, clipped=clipped)
            result = policy.step(case.state, marked, case.images, call=_call(services))
            np.testing.assert_array_equal(result.chunk.actions, first.chunk.actions)
            np.testing.assert_array_equal(result.chunk.clipped, clipped)
        finally:
            try:
                policy.close()
            finally:
                services.close()

class ChunkPolicyChecks:
    """Subclass with the source root in the independently copied bundle."""

    def build(self, tmp_path):
        return load_case(self.root, tmp_path)[1]

    def test_direct_sequence_and_two_instance_isolation(self, tmp_path):
        first_root, second_root = tmp_path / 'first', tmp_path / 'second'
        first_root.mkdir()
        second_root.mkdir()
        cases = [self.build(first_root), self.build(second_root)]
        policies = [case.factory() for case in cases]
        services = [LocalPolicyServices(source_id=self.root.name, instance_id=f'direct-{index}', policy_root=self.root)
                    for index in range(2)]
        images = _frames()
        before = {name: frame.copy() for name, frame in images.items()}
        try:
            for case, policy, binding in zip(cases, policies, services):
                policy.validate_config(case.config, policy_root=self.root)
                policy.initialize(case.config, services=binding)
                assert policy.policy_config is case.config
                result = policy.step(case.state, [], images, call=_call(binding))
                assert isinstance(result, PolicyResult) and result.control is None
                case.expected_result(result)
                assert not result.chunk.actions.flags.writeable
                # Repeated inference does not mean the robot consumed a target.
                unchanged = policy.step(case.state, result.chunk, images, call=_call(binding))
                np.testing.assert_array_equal(unchanged.chunk.actions, result.chunk.actions)
                markers = np.zeros(result.chunk.actions.shape, dtype=np.bool_)
                markers[0, 0] = True
                marked = ActionChunk(result.chunk.actions, result.chunk.modes, clipped=markers)
                forwarded = policy.step(case.state, marked, images, call=_call(binding))
                np.testing.assert_array_equal(forwarded.chunk.clipped, markers)
                if policy.capabilities.observe:
                    policy.observe(case.state, images, call=_call(binding, 1))
                    policy.observe(case.state, images, call=_call(binding, 3))
                    assert policy.history.tick == 3
                remaining = ActionChunk(result.chunk.actions[3:], result.chunk.modes[3:])
                next_result = policy.step(case.state, remaining, images, call=_call(binding, 3))
                assert next_result.chunk.actions.shape[1] == 14
                policy.reset()
                policy.resume()
                resumed = policy.step(case.state, [], images, call=_call(binding, 0, 2))
                case.expected_result(resumed)
            policies[0].close()
            cases[0].after_release()
            assert not policies[1].backend.closed
            policies[1].reset()
            result = policies[1].step(cases[1].state, [], images, call=_call(services[1], 0, 3))
            cases[1].expected_result(result)
            for name in images:
                np.testing.assert_array_equal(images[name], before[name])
                assert not images[name].flags.writeable
        finally:
            for policy, binding in zip(policies, services):
                policy.close()
                binding.close()

    def test_partial_initialization_closes_backend_once(self, tmp_path):
        import pytest
        case = self.build(tmp_path)
        policy = case.factory()
        backend = policy._provided_backend
        closes = []
        original_close = backend.close
        def close():
            closes.append(True)
            original_close()
        def fail():
            raise RuntimeError('injected load failure')
        backend.close = close
        backend.load = fail
        binding = LocalPolicyServices(source_id=self.root.name, instance_id='failed', policy_root=self.root)
        try:
            with pytest.raises(RuntimeError, match='injected load failure'):
                policy.initialize(case.config, services=binding)
            policy.close()
            policy.close()
            assert closes == [True]
            with pytest.raises(RuntimeError):
                policy.initialize(case.config, services=binding)
        finally:
            policy.close()
            binding.close()

    def test_validate_config_is_side_effect_free_before_initialize(self, tmp_path):
        import pytest
        case = self.build(tmp_path)
        policy = case.factory()
        candidate = copy.deepcopy(case.config)
        candidate['params']['model_config_path'] = 'missing-model.json'
        with pytest.raises((ValueError, FileNotFoundError)):
            policy.validate_config(candidate, policy_root=tmp_path)
        assert not hasattr(policy, '_executor')
        assert case.config['params']['model_config_path'] != 'missing-model.json'
        policy.close()
