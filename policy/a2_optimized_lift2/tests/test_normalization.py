from pathlib import Path
import numpy as np
import json
import pytest

from fixtures_history import frames, model_file
from rc_policy_sdk.testing import load_entry

SOURCE = Path(__file__).resolve().parents[1]


def entry():
    return load_entry(SOURCE, sources=('src',))


STATE_MEAN = np.arange(14, dtype=np.float32) + 10
STATE_STD = np.arange(14, dtype=np.float32) / 10 + 2
ACTION_MEAN = np.arange(14, dtype=np.float32) / 5 - 1
ACTION_STD = np.arange(14, dtype=np.float32) / 10 + .5
MODEL_COLUMNS = [0, 1, 2, 3, 4, 5, 7, 8, 9, 10, 11, 12, 13, 15]


@pytest.fixture
def mixed_checkpoint(tmp_path):
    path = model_file(tmp_path)
    stats_path = tmp_path / 'weights/stats.json'
    stats = json.loads(stats_path.read_text())
    lift2 = {}
    for prefix, means, stds in [('states', STATE_MEAN, STATE_STD),
                               ('actions', ACTION_MEAN, ACTION_STD)]:
        for name, start, end in [('left_joint', 0, 6), ('left_gripper', 6, 7),
                                 ('right_joint', 7, 13), ('right_gripper', 13, 14)]:
            lift2[f'{prefix}.{name}.position'] = {
                'mean': means[start:end].tolist(), 'std': stds[start:end].tolist()}
    stats['arx_lift2'] = lift2
    stats_path.write_text(json.dumps(stats))
    return path


@pytest.mark.usefixtures('isolated_vendor')
@pytest.mark.parametrize('action_mode', ['delta', 'abs'])
def test_lift2_backend_uses_native_state_and_action_statistics(mixed_checkpoint, monkeypatch, action_mode):
    torch = pytest.importorskip('torch')
    from rc_a2_optimized_lift2.a2.backend import OptimizedBackend

    module = entry()
    train = mixed_checkpoint.parent / 'weights/train_config.json'
    raw = json.loads(train.read_text())
    raw['dataset']['action_mode'] = action_mode
    train.write_text(json.dumps(raw))
    monkeypatch.setattr(OptimizedBackend, 'load', OptimizedBackend.prepare_transforms)
    monkeypatch.setattr(OptimizedBackend, 'warmup', lambda self: None)
    manifest = {'execution': {'control_mode': 'qpos'}, 'params': {'model_config_path': mixed_checkpoint.name}}
    from rc_policy_sdk.offline import LocalPolicyServices
    services = LocalPolicyServices(source_id=SOURCE.name, instance_id='normalization', policy_root=mixed_checkpoint.parent)
    context = module()
    context.initialize(manifest, services=services)
    try:
        backend = context.backend
        assert isinstance(backend, OptimizedBackend) and backend.schema.robot_type == 'arx_lift2'
        qpos = np.arange(14, dtype=np.float32) + 5
        observed = backend.prepare_sample(qpos, frames(), 'test')['observation.state']
        expected = np.zeros(32, np.float32)
        expected[MODEL_COLUMNS] = (qpos - STATE_MEAN) / (STATE_STD + 1e-6)
        np.testing.assert_allclose(observed, expected, rtol=1e-6)
        prediction = (torch.arange(32, dtype=torch.float32) / 10).repeat(1, 50, 1)
        actions = backend.finalize_actions(prediction, qpos)
        expected = (np.array(MODEL_COLUMNS) / 10) * (ACTION_STD + 1e-6) + ACTION_MEAN
        if action_mode == 'delta':
            expected += np.where(np.isin(np.arange(14), [6, 13]), 0, qpos)
        np.testing.assert_allclose(actions, np.tile(expected, (50, 1)), rtol=1e-6, atol=1e-6)
    finally:
        context.close()
        services.close()
