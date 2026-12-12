from config_helpers import read_config
from project_templates import template_path, copy_templates
import importlib.util
import json
from pathlib import Path

import pytest

from source_helpers import policy_case
from chunk_helpers import Model, images

ROOT = Path(__file__).resolve().parents[1]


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


@pytest.mark.parametrize('identity,workflow', [policy_case('qwen35_single', 'single'), policy_case('qwen35_twostage', 'two_stage')])
def test_independent_entries_bind_workflow_and_use_registered_reload(identity, workflow, model_config, monkeypatch):
    directory = ROOT / 'policy' / identity
    assert (directory / 'main.py').exists(), 'independent policy entry is missing'
    spec = importlib.util.spec_from_file_location(identity, directory / 'main.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    config = read_config(template_path(directory / 'policy.yaml'))
    from robot_control.config import validate_policy
    from rc_policy_sdk.commands import command_specs, resolve_handlers
    validate_policy(config)
    commands = command_specs(config)
    assert commands['switch-model']['effect'] == 'reload_policy'
    own_model = read_config(template_path(directory / 'model.json'))
    assert own_model['model']['workflow'] == workflow
    assert own_model['model']['checkpoint']
    path, value = model_config
    value['model']['workflow'] = workflow
    path.write_text(json.dumps(value))
    config['params']['model_config_path'] = str(path)
    from rc_policy_sdk.offline import LocalPolicyServices
    backend = Model()
    services = LocalPolicyServices(source_id=identity, instance_id='qwen-test', policy_root=directory)
    context = module.Policy(backend=backend)
    context.initialize(config, services=services)
    try:
        from rc_policy_sdk import PolicyCall
        call = PolicyCall(observation_id='0', consumed_actions=0, control_epoch=1, config_version=1, context_id=services.identity.context_id)
        chunk = context.step({'qpos': [0] * 14}, [], images(), call=call).chunk.actions
        assert chunk.shape == (50, 14)
        handler = resolve_handlers(context, commands)['switch-model']
        assert handler(str(path)) == {'params.model_config_path': str(path)}
        value['model']['workflow'] = 'single' if workflow == 'two_stage' else 'two_stage'
        path.write_text(json.dumps(value))
        with pytest.raises(ValueError, match='workflow'): handler(str(path))
        context.reset()
    finally:
        context.close()
        services.close()
    assert [name for name, _ in backend.events].count('close') == 1


@pytest.mark.parametrize('identity,workflow', [policy_case('qwen35_single', 'single'), policy_case('qwen35_twostage', 'two_stage')])
def test_entry_uses_task_override_from_original_manifest(identity, workflow, model_config, monkeypatch):
    directory = ROOT / 'policy' / identity
    spec = importlib.util.spec_from_file_location(identity, directory / 'main.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    config = read_config(template_path(directory / 'policy.yaml'))
    config['params']['task'] = 'initial task'
    path, value = model_config
    value['model']['workflow'] = workflow
    path.write_text(json.dumps(value))
    config['params']['model_config_path'] = str(path)
    from rc_policy_sdk.offline import LocalPolicyServices
    backend = Model()
    services = LocalPolicyServices(source_id=identity, instance_id='qwen-test', policy_root=directory)
    context = module.Policy(backend=backend)
    context.initialize(config, services=services)
    try:
        from rc_policy_sdk import PolicyCall
        call = PolicyCall(observation_id='0', consumed_actions=0, control_epoch=1, config_version=1, context_id=services.identity.context_id)
        chunk = context.step({'qpos': [0] * 14}, [], images(), call=call).chunk.actions
        assert backend.calls[-1][2] == 'initial task'
        from rc_policy_sdk.configuration import apply_patch
        from rc_policy_sdk.commands import command_specs, resolve_handlers
        specs = command_specs(config)
        assert specs['switch-task']['effect'] == 'update_config'
        handler = resolve_handlers(context, specs)['switch-task']
        patch = handler('updated task')
        assert patch == {'params.task': 'updated task'}
        assert config['params']['task'] == 'initial task'  # Only the RC/SDK transaction commits.
        for invalid in ('', ' \n\t'):
            with pytest.raises(ValueError, match='task'):
                handler(invalid)
        apply_patch(config, patch)
        call = PolicyCall(observation_id='1', consumed_actions=1, control_epoch=1, config_version=1, context_id=services.identity.context_id)
        context.step({'qpos': [0] * 14}, chunk[1:], images(), call=call)
        assert backend.calls[-1][2] == 'updated task'
        assert [name for name, _ in backend.events].count('load') == 1
    finally:
        context.close()


@pytest.mark.parametrize('identity', [policy_case('qwen35_single'), policy_case('qwen35_twostage')])
def test_entry_discovery_does_not_import_model_framework(tmp_path, identity):
    from robot_control.config import PolicyRegistry
    import subprocess
    import sys
    copy_templates(ROOT / 'policy' / identity, tmp_path / 'policy' / identity)
    registry = PolicyRegistry(tmp_path / 'policy')
    assert registry.get(identity).config['id'] == identity
    assert 'conda_env' not in registry.get(identity).config
    package = 'rc_qwen35_twostage' if identity=='qwen35_twostage' else 'rc_qwen35_policy'
    script = 'import sys; import '+package+'; assert not ({"torch", "transformers", "rclpy"} & sys.modules.keys())'
    result = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True,
                            env={'PYTHONPATH': str(ROOT / 'policy' / identity / 'src')})
    assert result.returncode == 0, result.stderr
