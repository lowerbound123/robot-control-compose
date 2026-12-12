"""Signed gripper offsets belong to a new prediction, never a cached command."""
import copy
import importlib.util
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pytest
from chunk_helpers import Model
from config_helpers import read_config
from pi05_helpers import checkpoint_fixture as native_checkpoint_fixture
from pi05_lift2_helpers import checkpoint_fixture
from pi05_task_helpers import step
from rc_policy_sdk.offline import LocalPolicyServices
from source_helpers import policy_case

ROOT = Path(__file__).resolve().parents[1]
SOURCES = ('pi05', 'pi05_lift2')


@pytest.fixture(params=[policy_case(name) for name in SOURCES], ids=['pi05_acone_gripper', 'pi05_lift2_gripper'])
def entry(request):
    source = ROOT/'policy'/request.param
    spec = importlib.util.spec_from_file_location('delta_'+request.param, source/'main.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    manifest = read_config(source/'policy.yaml.example')
    manifest['params'].update(gripper_upper_threshold=2., gripper_lower_threshold=0.,
                              gripper_upper_value='+0.5', gripper_lower_value='-0.5')
    return module, manifest, request.param


@pytest.fixture
def running(entry, tmp_path):
    module, manifest, source = entry
    build_checkpoint = native_checkpoint_fixture if source == 'pi05' else checkpoint_fixture
    path, *_ = build_checkpoint(tmp_path)
    manifest['params']['model_config_path'] = str(path)
    model = Model()
    services = LocalPolicyServices(source_id=source, instance_id=source, policy_root=tmp_path)
    policy = module.Policy(backend=model)
    model.output[:, :6] = .125
    model.output[:, 7:13] = .25
    model.output[:, [6, 13]] = [3., -1.]
    try:
        policy.initialize(manifest, services=services)
        yield manifest, policy, model
    finally:
        model.gate.set()
        policy.close()
        services.close()


@pytest.mark.parametrize('raw,value,expected', [
    ('0.5', .5, [.5, .5]), ('-0.5', -.5, [-.5, -.5]),
    ('"+0.5"', '+0.5', [3.5, -.5]), ('"-0.5"', '-0.5', [2.5, -1.5]),
    ('"+5e-1"', '+5e-1', [3.5, -.5]), ('"-.5"', '-.5', [2.5, -1.5]),
])
def test_numbers_assign_and_signed_strings_offset_model_values(running, raw, value, expected):
    manifest, policy, model = running
    for name in ('gripper_upper_value', 'gripper_lower_value'):
        policy.configure(manifest, 'params.'+name, raw, lambda _:pytest.fail('ordinary update'))
        assert type(manifest['params'][name]) is type(value) and manifest['params'][name] == value
    before = model.output.copy()
    output = step(policy, [], 0)
    np.testing.assert_allclose(output[:, [6,13]], np.tile(expected, (50,1)))
    np.testing.assert_array_equal(output[:, :6], before[:, :6])
    np.testing.assert_array_equal(output[:, 7:13], before[:, 7:13])
    np.testing.assert_array_equal(model.output, before)
    np.testing.assert_array_equal(policy.canonical, output)


def test_cached_prefixes_and_identical_new_predictions_never_accumulate_delta(running):
    _, policy, model = running
    chunk = step(policy, [], 0)
    for count in range(1, 5):
        expected = chunk[1:].copy()
        chunk = step(policy, chunk[1:], count)
        np.testing.assert_array_equal(chunk, expected)
    assert len(model.calls) == 1
    for count in (50, 100, 150):
        chunk = step(policy, [], count)
        np.testing.assert_allclose(chunk[:, [6,13]], np.tile([3.5,-1.5], (50,1)))
    assert len(model.calls) == 4
    np.testing.assert_array_equal(model.output[:, 6], 3.)


def test_inflight_prediction_uses_submission_rules_and_new_epoch_uses_new_rules(running):
    manifest, policy, model = running
    model.gate.clear()
    with ThreadPoolExecutor(1) as caller:
        future = caller.submit(step, policy, [], 0)
        assert model.started.wait(1)
        # Change the live dictionary after submission to exercise snapshot ownership.
        manifest['params']['gripper_upper_value'] = '+2.0'
        model.gate.set()
        output = future.result(3)
    np.testing.assert_array_equal(output[:, 6], 3.5)
    fresh = step(policy, [], 1, epoch=2, version=2)
    np.testing.assert_array_equal(fresh[:, 6], 5.)
    assert sum(name == 'load' for name, _ in model.events) == 1


@pytest.mark.parametrize('value', ['0.5', '', '+', '--0.5', '+1+2', '+NaN', '-Infinity',
                                   '+1e100', '+ 0.5', ' +0.5', '+0.5 ', '+1_000'])
def test_invalid_delta_rejects_candidate_without_mutating_active_config(entry, value):
    module, manifest, _ = entry
    policy = module.Policy()
    for name in ('gripper_upper_value', 'gripper_lower_value'):
        before = copy.deepcopy(manifest)
        with pytest.raises(ValueError, match=name):
            policy.configure(manifest, 'params.'+name, json.dumps(value), lambda _:pytest.fail('no effect'))
        assert manifest == before


def test_addition_overflow_rejects_prediction_without_changing_model_output(running):
    manifest, policy, model = running
    manifest['params']['gripper_upper_value'] = '+3e38'
    model.output[:, 6] = np.float32(3e38)
    before = model.output.copy()
    with pytest.raises(ValueError, match='float32|finite'):
        step(policy, [], 0)
    np.testing.assert_array_equal(model.output, before)
    assert policy._failure is not None


def test_upper_priority_and_no_cascading_delta_or_overflow_on_unmatched_rules(running):
    manifest, policy, model = running
    manifest['params'].update(gripper_upper_threshold=2., gripper_upper_value='-3.0',
                              gripper_lower_threshold=2., gripper_lower_value='+3.0')
    model.output[:, [6,13]] = [2., 1.]
    output = step(policy, [], 0)
    np.testing.assert_allclose(output[:, [6,13]], np.tile([-1.,4.], (50,1)))
    # A delta for a rule that never wins must not produce a spurious overflow.
    manifest['params'].update(gripper_upper_value=0., gripper_lower_value='+3e38',
                              gripper_lower_threshold=1e40)
    model.output[:, [6,13]] = np.float32(3e38)
    output = step(policy, [], 50, epoch=2, version=2)
    np.testing.assert_array_equal(output[:, [6,13]], 0.)


def test_disabled_lower_rule_keeps_raw_values_and_monitor_remains_preprocessing(running):
    manifest, policy, model = running
    manifest['params']['gripper_lower_threshold'] = None
    output = step(policy, [], 0)
    np.testing.assert_array_equal(output[:,6],3.5)
    np.testing.assert_array_equal(output[:,13],-1.)
    monitor = getattr(policy, 'monitor', lambda: {})()
    if 'left_gripper_raw' in monitor:
        assert monitor['left_gripper_raw'] == str([3.] * 50)
        assert monitor['right_gripper_raw'] == str([-1.] * 50)


@pytest.mark.parametrize('threshold', [-.8, -1.2, .1, .3])
def test_float32_threshold_equality_is_preserved_for_upper_and_lower_rules(running, threshold):
    manifest, policy, model = running
    manifest['params'].update(gripper_upper_threshold=threshold, gripper_lower_threshold=threshold)
    model.output[:, [6,13]] = threshold
    output = step(policy, [], 0)
    np.testing.assert_allclose(output[:,[6,13]],model.output[:,[6,13]]+.5,rtol=1e-6)
    manifest['params']['gripper_upper_threshold'] = threshold+1
    output = step(policy, [], 50, epoch=2, version=2)
    np.testing.assert_allclose(output[:,[6,13]],model.output[:,[6,13]]-.5,rtol=1e-6)
