from pathlib import Path

import pytest

from config_helpers import read_config
from project_templates import template_path
from source_helpers import policy_case

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('identity', [policy_case('qwen35_single'), policy_case('qwen35_twostage')])
def test_task_uses_existing_hot_patch_validation(identity):
    from robot_control.config import changed_config
    from rc_policy_sdk.configuration import apply_patch
    if identity == 'qwen35_single':
        from rc_qwen35_policy.configuration import validate_manifest
    else:
        from rc_qwen35_twostage.configuration import validate_manifest

    manifest = read_config(template_path(ROOT / 'policy' / identity / 'policy.yaml'))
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
