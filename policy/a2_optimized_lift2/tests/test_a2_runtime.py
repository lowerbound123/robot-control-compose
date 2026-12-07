import copy
import json
from pathlib import Path
import numpy as np
import pytest
from rc_policy_sdk.testing import example_config
from fixtures_history import model_file, Backend, config, step
from rc_a2_optimized_lift2 import A2OptimizedLift2Policy
from rc_policy_sdk.offline import LocalPolicyServices

SOURCE = Path(__file__).resolve().parents[1]


def test_lift2_preflight_and_model_changes_require_lift2_statistics(tmp_path, monkeypatch):
    path = model_file(tmp_path)
    stats = path.parent / 'weights/stats.json'
    acone_only = stats.read_text()
    manifest = example_config(SOURCE)
    services = LocalPolicyServices(source_id=SOURCE.name, instance_id='configured', policy_root=tmp_path)
    policy = A2OptimizedLift2Policy(backend=Backend())
    with pytest.raises(ValueError, match='arx_lift2'):
        policy.validate_config(manifest, policy_root=tmp_path)
    stats.write_text(json.dumps({'arx_lift2': json.loads(acone_only)['arx_acone']}))
    context = policy
    context.initialize(manifest, services=services)
    try:
        assert context.robot_type == context.monitor()['robot_type'] == 'arx_lift2'
        candidate, effects = copy.deepcopy(manifest), []
        context.configure(candidate, 'params.model_config_path', str(path), effects.append)
        assert effects == ['reinitialize']
        assert context.switch_model(str(path)) == {'params.model_config_path': path.name}
        effects.clear()
        context.configure(candidate, 'model_config.transition.trunk_mode', 'close', effects.append)
        assert not effects and context.export_config(candidate)['files'][0]['data']['transition']['trunk_mode'] == 'close'
        with pytest.raises(ValueError, match='close or tail'):
            context.configure(candidate, 'model_config.transition.trunk_mode', 'now', effects.append)
        stats.write_text(acone_only)
        with pytest.raises(ValueError, match='arx_lift2'):
            context.switch_model(str(path))
        with pytest.raises(ValueError, match='arx_lift2'):
            context.configure(candidate, 'params.model_config_path', str(path), effects.append)
    finally:
        context.close()
        services.close()

def test_lift2_uses_gripper_defaults_without_explicit_params():
    backend = Backend()
    from rc_a2_optimized_lift2.a2.runtime import OptimizedPolicy
    from rc_a2_optimized_lift2.gripper import process_grippers
    class Lift2Engine(OptimizedPolicy):
        robot_type = 'arx_lift2'
        _process = staticmethod(A2OptimizedLift2Policy._process)
    policy = Lift2Engine({**config(), 'inference': {'generate_language': []}}, backend=backend)
    try:
        backend.output[:, 6] = 2.49
        backend.output[:, 13] = 2.5
        actions = step(policy, [], 0)
        np.testing.assert_array_equal(actions[:, 6], 0.)
        np.testing.assert_allclose(actions[:, 13], 4.9)
        np.testing.assert_array_equal(actions[:, :6], backend.output[:, :6])
        policy.policy_config['params'] = {'gripper_lower_threshold': None, 'gripper_upper_value': '+0.5'}
        actions = step(policy, [], 1)
        np.testing.assert_array_equal(actions[:, 6], backend.output[:, 6])
        np.testing.assert_allclose(actions[:, 13], 3.)
    finally:
        policy.close()
