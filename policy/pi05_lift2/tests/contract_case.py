from functools import partial
from rc_policy_sdk.testing import FixedActionBackend, expect_joints
from unittest.mock import patch
import json
from pathlib import Path

from rc_policy_sdk.testing import PolicyContractCase, example_config, load_entry

ROOT = Path(__file__).resolve().parents[1]


CAMERAS = {'head': 'observation.images.image0', 'left_wrist': 'observation.images.image1',
           'right_wrist': 'observation.images.image2'}


def write_json(path, value):
    path.write_text(json.dumps(value))


def checkpoint_fixture(root, horizon=50, execute=None):
    checkpoint, tokenizer = root / 'weights', root / 'tokenizer'
    checkpoint.mkdir()
    tokenizer.mkdir()
    cfg = {'type': 'pi05', 'n_obs_steps': 1, 'input_features': {'observation.state': {'type': 'STATE', 'shape': [32]}}, 'output_features': {'action': {'type': 'ACTION', 'shape': [32]}}, 'device': 'cuda:0', 'use_amp': False, 'push_to_hub': False, 'private': None, 'tags': None, 'license': None, 'paligemma_variant': 'gemma_2b', 'action_expert_variant': 'gemma_300m', 'dtype': 'bfloat16', 'chunk_size': 50, 'n_action_steps': 50, 'max_state_dim': 32, 'max_action_dim': 32, 'num_inference_steps': 10, 'time_sampling_beta_alpha': 1.5, 'time_sampling_beta_beta': 1.0, 'time_sampling_scale': 0.999, 'time_sampling_offset': 0.001, 'min_period': 0.004, 'max_period': 4.0, 'image_resolution': [224, 224], 'empty_cameras': 0, 'tokenizer_max_length': 200, 'normalization_mapping': {'VISUAL': 'IDENTITY', 'STATE': 'QUANTILES', 'ACTION': 'QUANTILES'}, 'gradient_checkpointing': True, 'compile_model': False, 'compile_mode': 'max-autotune', 'freeze_vision_encoder': False, 'train_expert_only': False, 'optimizer_lr': 5e-05, 'optimizer_betas': [0.9, 0.95], 'optimizer_eps': 1e-08, 'optimizer_weight_decay': 0.01, 'optimizer_grad_clip_norm': 1.0, 'scheduler_warmup_steps': 2000, 'scheduler_decay_steps': 200000, 'scheduler_decay_lr': 5e-05}
    cfg.update(chunk_size=horizon, n_action_steps=execute or horizon, dtype='float32')
    train = {'dataset': {'type': 'pi05', 'action_mode': 'delta', 'repack_transforms': {'inputs': [], 'outputs': []}, 'data_transforms': {'inputs': [{'type': 'delta_action', 'mask': None, 'mapping': {}, 'robot_type': None, 'relative_pose_slices': None}, {'type': 'resize_with_pad', 'height': 224, 'width': 224, 'mode': 'bilinear', 'mapping': {}}, {'type': 'normalize', 'selected_keys': None, 'mode': 'mean_std', 'norm_stats': {}}, {'type': 'compose_fields', 'mapping': {}}, {'type': 'pi05_gemma_tokenizer', 'pretrained_model_name_or_path': 'google/paligemma-3b-pt-224', 'max_length': 200, 'max_state_dim': 32, 'task_key': 'task', 'padding_side': 'right', 'padding': 'max_length', 'truncation': True}, {'type': 'pad_state_and_action', 'max_state_dim': 32, 'max_action_dim': 32}, {'type': 'remap_image_key', 'mapping': {}}, {'type': 'unify_pi05_inputs'}], 'outputs': []}, 'model_transforms': {'inputs': [], 'outputs': []}}}
    write_json(checkpoint / 'config.json', cfg)
    write_json(checkpoint / 'train_config.json', train)
    (checkpoint / 'model.safetensors').write_bytes(b'metadata-only-test')
    stats = {}
    for group in ('states', 'actions'):
        for part, size in (('left_joint', 6), ('left_gripper', 1), ('right_joint', 6), ('right_gripper', 1)):
            stats[f'{group}.{part}.position'] = {
                'mean': [1. if group == 'states' else 10.] * size,
                'std': [2.] * size,
            }
    write_json(checkpoint / 'stats.json', {'arx_lift2': stats, 'arx_acone': {}})
    write_json(tokenizer / 'tokenizer_config.json', {})
    write_json(tokenizer / 'tokenizer.json', {})
    raw = {'model': {'checkpoint': 'weights', 'tokenizer_path': 'tokenizer',
                     'device': 'cpu', 'warmup_runs': 0},
           'runtime': {'instruction': 'pick up the object'},
           'observations': {'camera_map': dict(CAMERAS)},
           'actions': {'representation': 'delta_joint'}, 'execution': {}}
    path = root / 'model.json'
    write_json(path, raw)
    return path, raw, cfg, train, stats


def build_case(tmp_path):
    entry = load_entry(ROOT, sources=('src',))
    config = example_config(ROOT)
    path, *_ = checkpoint_fixture(tmp_path, horizon=8)
    config['params']['model_config_path'] = str(path)
    backend = FixedActionBackend(8)
    adapter = patch.object(entry, 'AsyncPi05Policy', partial(entry.AsyncPi05Policy, backend=backend))
    return PolicyContractCase(entry, config, expect_joints(backend.chunk_size, grippers=(4.9, 4.9)), backend=adapter,
                              after_release=backend.verify_closed,
                              inject_timeout=backend.inject_timeout)
