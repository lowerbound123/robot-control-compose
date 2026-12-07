import json
import time

import pytest

from robot_control.config import PolicyRecord
from robot_control.deployment_profile import validate_host_bundle
from rc_policy_sdk.host import PolicyHost
from test_runtime_manager import manager


def bundle(folder):
    folder.mkdir()
    (folder / 'tests').mkdir()
    (folder / 'tests/contract_case.py').touch()
    (folder / 'main.py').write_text(
        'from rc_policy_sdk import BasePolicy\n'
        'class Policy(BasePolicy):\n'
        '    def step(self, state, action_chunk, images, *, call):\n'
        '        return self.make_result([state["qpos"]])\n')
    (folder / 'bundle.json').write_text(json.dumps(dict(bundle_version=2, source_id=folder.name, policy_version='1.0.0',
        sdk_requirement='==0.20.0', required_capabilities=['configure'], entry_file='main.py', entry_class='Policy', policy_api_version=2,
        image_policy_root='/opt/my-policy', config_schema_version=0, migration_entry=None,
        contract_entry='tests/contract_case.py:build_case', assets=[])))
    return PolicyRecord(folder, dict(id=folder.name))


def test_packaged_image_runs_without_host_sources(tmp_path, monkeypatch):
    runtime, engine = manager(tmp_path)
    record = bundle(tmp_path / 'demo')
    manifest = tmp_path / 'release.json'
    manifest.write_text(json.dumps({'components': [{'name':'policy/demo', 'image_digest':'sha256:pinned'}]}))
    monkeypatch.setenv('RC_RELEASE_MANIFEST',str(manifest))
    (record.directory / 'compose.yaml').write_text(json.dumps({'services': {'policy': {'image':'baseline:local'}}}))
    inspected = []
    def run(args, **kwargs):
        if args[:2] == ['image','inspect']:
            inspected.append(args[-1])
        return engine(args, **kwargs)
    runtime.runner = run
    spec = runtime.prepare_spec(record, deadline=time.monotonic()+4)
    service = json.loads(spec.model_json)['services']['policy']
    assert inspected == ['sha256:pinned']
    assert service['entrypoint'] == ['python', '-m', 'rc_policy_sdk.host']
    assert service['command'][-2:] == ['--policy-directory','/opt/my-policy']
    assert [mount['type'] for mount in service['volumes']] == ['volume']
    host = PolicyHost(record.directory, record.source_id, policy_directory=record.directory)
    assert host.preflight(record.source_id)['directory'] == str(record.directory)


@pytest.mark.parametrize('subpath', ['', '/src', '/main.py'])
def test_explicit_override_survives_and_can_be_removed(tmp_path, subpath):
    runtime, engine = manager(tmp_path)
    record = bundle(tmp_path / 'demo')
    model = {'services': {'policy': {'image':'baseline', 'environment':{'PYTHONPATH':'/opt/my-policy/src'}}}}
    (record.directory / 'compose.yaml').write_text(json.dumps(model))
    model['services']['policy']['volumes'] = [dict(type='bind', source='.' + subpath, target='/opt/my-policy' + subpath)]
    (record.directory / 'compose.dev.yaml').write_text(json.dumps(model))
    def run(args, **kwargs):
        if 'config' in args:
            return (record.directory / ('compose.dev.yaml' if args.count('-f') == 2 else 'compose.yaml')).read_text()
        return engine(args, **kwargs)
    runtime.runner = run
    for development in (True, False):
        runtime.context['policy_dev'] = ['demo'] if development else []
        service = json.loads(runtime.prepare_spec(record, deadline=time.monotonic()+4).model_json)['services']['policy']
        assert [m['target'] for m in service['volumes'] if m['type']=='bind'] == (['/opt/my-policy'+subpath] if development else [])
        assert service['environment']['PYTHONPATH'] == '/opt/my-policy/src'


def test_required_capability_or_version_rejected_before_load(tmp_path):
    record = bundle(tmp_path / 'demo')
    validate_host_bundle(record.directory, {'sdk_version':'0.20.0','configure':True})
    for hello in ({'sdk_version':'0.20.0'}, {'sdk_version':'0.18.0','configure':True}, {}):
        with pytest.raises(RuntimeError):
            validate_host_bundle(record.directory, hello)
