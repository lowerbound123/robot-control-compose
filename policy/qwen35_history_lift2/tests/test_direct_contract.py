"""Direct class calls use owned NumPy inputs and an explicit source root."""
import copy
import importlib.util
from pathlib import Path

import numpy as np
import pytest

from rc_policy_sdk import ActionChunk, PolicyCall, PolicyImages, PolicyResult
from rc_policy_sdk.offline import LocalPolicyServices
from contract_case import build_case
from rc_qwen35_history_lift2 import Qwen35HistoryLift2Policy

ROOT = Path(__file__).resolve().parents[1]


def call(services, consumed=0, epoch=1):
    return PolicyCall(observation_id=f"frame-{consumed}", consumed_actions=consumed,
                      control_epoch=epoch, config_version=1,
                      context_id=services.identity.context_id)


def frames():
    return PolicyImages.from_arrays(
        {name: np.zeros((8, 12, 3), np.uint8) for name in ('head', 'left_wrist', 'right_wrist')},
        timestamps={name: 0.0 for name in ('head', 'left_wrist', 'right_wrist')})


def test_main_exports_same_lightweight_class():
    spec = importlib.util.spec_from_file_location('_class_contract_entry', ROOT / 'main.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.Policy is Qwen35HistoryLift2Policy
    assert not any(name in vars(module) for name in ('initialize', 'policy', 'reset_context', 'release'))
    policy = Qwen35HistoryLift2Policy()
    assert not hasattr(policy, '_executor')
    policy.close()
    policy.close()


def test_direct_sequence_and_two_instance_isolation(tmp_path):
    first_root, second_root = tmp_path / 'first', tmp_path / 'second'
    first_root.mkdir()
    second_root.mkdir()
    cases = [build_case(first_root), build_case(second_root)]
    policies = [case.factory() for case in cases]
    services = [LocalPolicyServices(source_id=ROOT.name, instance_id=f'direct-{index}', policy_root=ROOT)
                for index in range(2)]
    images = frames()
    before = {name: frame.copy() for name, frame in images.items()}
    try:
        for case, policy, binding in zip(cases, policies, services):
            policy.validate_config(case.config, policy_root=ROOT)
            policy.initialize(case.config, services=binding)
            assert policy.policy_config is case.config
            result = policy.step(case.state, [], images, call=call(binding))
            assert isinstance(result, PolicyResult) and result.control is None
            case.expected_result(result)
            assert not result.chunk.actions.flags.writeable
            # Repeated inference does not mean the robot consumed a target.
            unchanged = policy.step(case.state, result.chunk, images, call=call(binding))
            np.testing.assert_array_equal(unchanged.chunk.actions, result.chunk.actions)
            markers = np.zeros(result.chunk.actions.shape, dtype=np.bool_)
            markers[0, 0] = True
            marked = ActionChunk(result.chunk.actions, result.chunk.modes, clipped=markers)
            forwarded = policy.step(case.state, marked, images, call=call(binding))
            np.testing.assert_array_equal(forwarded.chunk.clipped, markers)
            if policy.capabilities.observe:
                policy.observe(case.state, images, call=call(binding, 1))
                policy.observe(case.state, images, call=call(binding, 3))
                assert policy.history.tick == 3
            remaining = ActionChunk(result.chunk.actions[3:], result.chunk.modes[3:])
            next_result = policy.step(case.state, remaining, images, call=call(binding, 3))
            assert next_result.chunk.actions.shape[1] == 14
            policy.reset()
            policy.resume()
            resumed = policy.step(case.state, [], images, call=call(binding, 0, 2))
            case.expected_result(resumed)
        policies[0].close()
        cases[0].after_release()
        assert not policies[1].backend.closed
        policies[1].reset()
        result = policies[1].step(cases[1].state, [], images, call=call(services[1], 0, 3))
        cases[1].expected_result(result)
        for name in images:
            np.testing.assert_array_equal(images[name], before[name])
            assert not images[name].flags.writeable
    finally:
        for policy, binding in zip(policies, services):
            policy.close()
            binding.close()


def test_partial_initialization_closes_backend_once(tmp_path):
    case = build_case(tmp_path)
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
    binding = LocalPolicyServices(source_id=ROOT.name, instance_id='failed', policy_root=ROOT)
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


def test_validate_config_is_side_effect_free_before_initialize(tmp_path):
    case = build_case(tmp_path)
    policy = case.factory()
    candidate = copy.deepcopy(case.config)
    candidate['params']['model_config_path'] = 'missing-model.json'
    with pytest.raises((ValueError, FileNotFoundError)):
        policy.validate_config(candidate, policy_root=tmp_path)
    assert not hasattr(policy, '_executor')
    assert case.config['params']['model_config_path'] != 'missing-model.json'
    policy.close()
