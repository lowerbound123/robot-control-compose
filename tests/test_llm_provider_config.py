"""Exercise the shipped manifests, setup and worker command handlers together."""
import json
from pathlib import Path

import pytest

from config_helpers import read_config
from source_helpers import policy_case
from rc_policy_sdk.commands import command_specs, resolve_handlers
from rc_policy_sdk.offline import OfflinePolicySession
from rc_policy_sdk.testing import load_case


ROOT = Path(__file__).resolve().parents[1]
PROFILES = [
    ('llm_direction', 'provider.yaml'),
    ('llm_direction', 'providers/openai.yaml'),
    ('llm_direction', 'providers/openai_compatible.yaml'),
    ('llm_direction', 'providers/openai_decisions.yaml'),
    ('llm_failure', 'provider.yaml'),
    ('llm_failure', 'providers/gpt-decision-choice.yaml'),
    ('llm_failure', 'providers/gpt-decision-predicate.yaml'),
    ('llm_failure', 'providers/gpt-decision-score.yaml'),
]


def prepare(tmp_path, policy, relative, monkeypatch, request):
    source = ROOT / 'policy' / policy
    folder = tmp_path / 'policy' / policy
    template = Path(relative + '.example')
    (folder / template).parent.mkdir(parents=True)
    for name in ('main.py', 'compose.yaml', 'policy.yaml.example', template):
        (folder / name).write_bytes((source / name).read_bytes())
    monkeypatch.syspath_prepend(str(ROOT / 'scripts'))
    from setup_project import setup
    # Supply local deployment metadata; config-only setup still prepares all files.
    monkeypatch.setattr('setup_project.os.getuid', lambda: 1000)
    monkeypatch.setattr('setup_project.prepare_context', lambda *args, **kwargs: dict(
        uid=1000, gid=1000, deployment_id='test', base_project='test', rpc_volume='rpc', connector_rpc_volume='connector-rpc',
        docker_socket='/tmp/test.sock', docker_gid=1000))
    (tmp_path / '.env.example').touch()
    setup(tmp_path, [policy], config_only=True)
    _, case = load_case(source, tmp_path)
    session = OfflinePolicySession(case.factory, config=case.config, source_id=policy, policy_root=folder)
    request.addfinalizer(session.close)
    config = read_config(folder / 'policy.yaml')
    commands = command_specs(config)
    assert commands['switch-provider']['effect'] == 'reload_policy'
    return folder, resolve_handlers(session.policy, commands)['switch-provider']


@pytest.mark.parametrize('policy,relative', [policy_case(*profile) for profile in PROFILES])
def test_setup_creates_private_profiles_only_once_and_handler_returns_only_path(tmp_path, monkeypatch, policy, relative, request):
    folder, switch = prepare(tmp_path, policy, relative, monkeypatch, request)
    path = folder / relative
    assert path.stat().st_mode & 0o777 == 0o600
    with pytest.raises(ValueError, match='api_key'):
        switch(relative)
    settings = {**read_config(path), 'api_key': 'local-test-credential'}
    if policy == 'llm_failure':
        settings['task'] = 'pick up the block'
    private = '# user comment\n' + json.dumps(settings)
    path.write_text(private)
    from setup_project import setup
    setup(tmp_path, [policy], config_only=True)
    assert path.read_text() == private
    assert switch(relative) == {'params.provider_config_path': relative}
    assert switch(str(path)) == {'params.provider_config_path': str(path)}


@pytest.mark.parametrize('raw', [
    'api_key: [local-test-credential\n',
    'api_key: !!bool local-test-credential\n',
    'api_key: &local-test-credential A\nmodel: &local-test-credential B\n',
    '%YAML 1.1\n---\napi_key: 12345e+6\n',
])
def test_invalid_yaml_does_not_quote_private_source(tmp_path, monkeypatch, recwarn, raw, request):
    folder, switch = prepare(tmp_path, 'llm_failure', 'provider.yaml', monkeypatch, request)
    path = folder / 'broken.yaml'
    path.write_text(raw)
    with pytest.raises(ValueError) as error:
        switch('broken.yaml')
    assert path.name in str(error.value)
    output = str(error.value) + str([str(w.message) for w in recwarn])
    assert 'local-test-credential' not in output and '12345e+6' not in output


def test_copying_entire_policy_tree_excludes_custom_private_profiles(tmp_path):
    from project_templates import copy_templates
    source = tmp_path / 'policy'
    folder = source / 'llm_failure' / 'providers'
    folder.mkdir(parents=True)
    (folder / 'private.yaml').write_text('api_key: local-only')
    (folder / 'public.yaml.example').write_text("api_key: ''")
    deployed = copy_templates(source, tmp_path / 'deployed') / 'llm_failure' / 'providers'
    assert not (deployed / 'private.yaml').exists()
    assert (deployed / 'public.yaml').is_file()
