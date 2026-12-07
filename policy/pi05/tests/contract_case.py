from functools import partial
from rc_policy_sdk.testing import FixedActionBackend, expect_joints
from unittest.mock import patch
import json
from pathlib import Path

from rc_policy_sdk.testing import PolicyContractCase, example_config, load_entry

ROOT = Path(__file__).resolve().parents[1]


CAMERAS = {'head': 'observation.images.head', 'left_wrist': 'observation.images.left_wrist',
           'right_wrist': 'observation.images.right_wrist'}


def write_json(path, value):
    Path(path).write_text(json.dumps(value))


def checkpoint_fixture(root, horizon=50, execute=None):
    checkpoint = root / 'weights'
    tokenizer = root / 'tokenizer'
    checkpoint.mkdir()
    tokenizer.mkdir()
    features = {'observation.state': {'type': 'STATE', 'shape': [14]},
                **{name: {'type': 'VISUAL', 'shape': [3, 224, 224]} for name in CAMERAS.values()}}
    cfg = {'type': 'pi05', 'input_features': features,
           'output_features': {'action': {'type': 'ACTION', 'shape': [14]}},
           'chunk_size': horizon, 'n_action_steps': execute or horizon,
           'max_state_dim': 32, 'max_action_dim': 32, 'empty_cameras': 0,
           'normalization_mapping': {'STATE': 'QUANTILES', 'ACTION': 'QUANTILES', 'VISUAL': 'IDENTITY'}}
    write_json(checkpoint / 'config.json', cfg)
    (checkpoint / 'model.safetensors').write_bytes(b'metadata-test-only')
    norm_config = {'features': {**features, **cfg['output_features']},
                   'norm_map': cfg['normalization_mapping']}
    pre = {'steps': [
        {'registry_name': 'rename_observations_processor', 'config': {'rename_map': {}}},
        {'registry_name': 'to_batch_processor', 'config': {}},
        {'registry_name': 'normalizer_processor', 'config': norm_config, 'state_file': 'pre_stats.safetensors'},
        {'registry_name': 'pi05_prepare_state_tokenizer_processor_step', 'config': {'max_state_dim': 32}},
        {'registry_name': 'tokenizer_processor', 'config': {'tokenizer_name': 'original/tokenizer'}},
        {'registry_name': 'device_processor', 'config': {'device': 'cuda'}},
    ]}
    post = {'steps': [
        {'registry_name': 'unnormalizer_processor', 'config': norm_config, 'state_file': 'post_stats.safetensors'},
        {'registry_name': 'device_processor', 'config': {'device': 'cpu'}},
    ]}
    write_json(checkpoint / 'policy_preprocessor.json', pre)
    write_json(checkpoint / 'policy_postprocessor.json', post)
    for name in ('pre_stats.safetensors', 'post_stats.safetensors'):
        (checkpoint / name).write_bytes(b'metadata-test-only')
    write_json(tokenizer / 'tokenizer_config.json', {})
    write_json(tokenizer / 'tokenizer.json', {})
    model = {'model': {'checkpoint': 'weights', 'tokenizer_path': 'tokenizer'},
             'runtime': {'instruction': 'pick up the object'},
             'observations': {'camera_map': dict(CAMERAS)},
             'actions': {'representation': 'absolute'}, 'execution': {}}
    path = root / 'model.json'
    write_json(path, model)
    return path, model, cfg, pre, post


def build_case(tmp_path):
    entry = load_entry(ROOT, sources=('src',))
    config = example_config(ROOT)
    path, *_ = checkpoint_fixture(tmp_path, horizon=8)
    config['params']['model_config_path'] = str(path)
    backend = FixedActionBackend(8)
    adapter = patch.object(entry, 'AsyncPi05Policy', partial(entry.AsyncPi05Policy, backend=backend))
    return PolicyContractCase(entry, config, expect_joints(backend.chunk_size, grippers=(5.0, 5.0)), backend=adapter,
                              after_release=backend.verify_closed,
                              inject_timeout=backend.inject_timeout)
