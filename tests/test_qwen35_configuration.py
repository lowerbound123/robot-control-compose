from config_helpers import read_config
import importlib
import json
from pathlib import Path
import sys

import pytest
from project_templates import template_path

PACKAGE = Path(__file__).resolve().parents[1] / 'policy/qwen35_single/src'
sys.path.insert(0, str(PACKAGE))


def loader():
    assert (PACKAGE / 'rc_qwen35_policy/configuration.py').exists(), 'local model configuration is missing'
    return importlib.import_module('rc_qwen35_policy.configuration').load_model_config


def valid_stats():
    values = {'min': [-1] * 14, 'max': [1] * 14, 'mean': [0] * 14, 'std': [1] * 14}
    return {'arx_acone': {'observation.state': values, 'action': values}}


@pytest.fixture
def model_config(tmp_path):
    checkpoint = tmp_path / 'weights'
    checkpoint.mkdir()
    (checkpoint / 'config.json').write_text(json.dumps({'type': 'qwen3_5vla_ki_wan', 'chunk_size': 50}))
    (checkpoint / 'stats.json').write_text(json.dumps(valid_stats()))
    (checkpoint / 'model.safetensors').write_bytes(b'fixture')
    value = {'model': {'checkpoint': 'weights', 'workflow': 'single'},
             'runtime': {'instruction': 'pick up the cup'}}
    path = tmp_path / 'single.json'
    path.write_text(json.dumps(value))
    return path, value


@pytest.mark.parametrize('identity', ['qwen35_single', 'qwen35_twostage'])
def test_task_uses_existing_hot_patch_validation(identity):
    from robot_control.config import changed_config
    from rc_policy_sdk.configuration import apply_patch
    from rc_qwen35_policy.configuration import validate_manifest

    manifest = read_config(template_path(PACKAGE.parents[2] / 'policy' / identity / 'policy.yaml'))
    candidate, hot = changed_config(manifest, 'params.task', '把杯子放到托盘里')
    assert hot
    validate_manifest(candidate)
    params = manifest['params']
    apply_patch(manifest, {'params.task': '把杯子放到托盘里'})
    assert manifest['params'] is params
    assert params['task'] == '把杯子放到托盘里'
    candidate, hot = changed_config(manifest, 'params.task', None)
    assert hot
    validate_manifest(candidate)
    assert candidate['params']['task'] is None
    with pytest.raises(ValueError, match='not hot reloadable'):
        apply_patch(manifest, {'params.model_config_path': 'other.json'})
