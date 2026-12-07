import copy
import json
from pathlib import Path
import numpy as np
import pytest
from rc_policy_sdk.testing import example_config, load_entry
from fixtures_history import model_file, Backend, config, step

SOURCE = Path(__file__).resolve().parents[1]


def entry():
    return load_entry(SOURCE, sources=('src',))


def test_lift2_preflight_and_model_changes_require_lift2_statistics(tmp_path, monkeypatch):
    module = entry()
    path = model_file(tmp_path)
    stats = path.parent / 'weights/stats.json'
    acone_only = stats.read_text()
    manifest = example_config(SOURCE)
    monkeypatch.setattr(module, 'POLICY_ROOT', tmp_path)
    policy = module.OptimizedPolicy
    monkeypatch.setattr(module, 'OptimizedPolicy', lambda model, **kwargs: policy(model, backend=Backend(), **kwargs))
    with pytest.raises(ValueError, match='arx_lift2'):
        module.initialize(manifest, runtime=None)
    stats.write_text(json.dumps({'arx_lift2': json.loads(acone_only)['arx_acone']}))
    context = module.initialize(manifest, runtime=None)
    try:
        assert context.robot_type == context.monitor()['robot_type'] == 'arx_lift2'
        candidate, effects = copy.deepcopy(manifest), []
        module.configure(context, candidate, 'params.model_config_path', str(path), effects.append)
        assert effects == ['reinitialize']
        assert module.switch_model(context, str(path)) == {'params.model_config_path': path.name}
        effects.clear()
        module.configure(context, candidate, 'model_config.transition.trunk_mode', 'close', effects.append)
        assert not effects and module.export_config(context, candidate)['files'][0]['data']['transition']['trunk_mode'] == 'close'
        with pytest.raises(ValueError, match='close or tail'):
            module.configure(context, candidate, 'model_config.transition.trunk_mode', 'now', effects.append)
        stats.write_text(acone_only)
        with pytest.raises(ValueError, match='arx_lift2'):
            module.switch_model(context, str(path))
        with pytest.raises(ValueError, match='arx_lift2'):
            module.configure(context, candidate, 'params.model_config_path', str(path), effects.append)
    finally:
        context.close()

def test_lift2_uses_gripper_defaults_without_explicit_params():
    backend = Backend()
    policy = entry().OptimizedPolicy({**config(), 'inference': {'generate_language': []}}, backend=backend)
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
