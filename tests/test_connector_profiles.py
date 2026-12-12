"""Connection profiles and the common policy switch contract."""
import copy
import json
from pathlib import Path

import pytest
from config_helpers import manifest, read_config

from robot_control.config import _validate_rc, validate_policy

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('value', ['reload_policy', '', None, True, 1])
def test_policy_rejects_unknown_connector_switch_action(value):
    config = manifest()
    config['execution']['on_connector_switch'] = value
    with pytest.raises(ValueError, match='on_connector_switch'):
        validate_policy(config)


def test_profile_selector_accepts_named_connection_but_rejects_inline_mix():
    config = read_config(ROOT / 'configs/rc.mock.yaml.example')
    config['robot'] = {'profile': 'lab-left'}
    config['robot_profiles_directory'] = 'robots'
    _validate_rc(config)
    config['robot']['backend'] = 'mock'
    with pytest.raises(ValueError):
        _validate_rc(config)


def test_profile_reads_fresh_file_without_accepting_paths_or_symlinks(tmp_path):
    from robot_control.connector_profiles import ConnectorProfiles
    folder = tmp_path / 'robots'
    folder.mkdir()
    path = folder / 'lab.yaml'
    path.write_text(json.dumps({'connector': 'body', 'source': 'mock', 'config': 'devices/first.yaml'}))
    profiles = ConnectorProfiles(folder)
    first = profiles.read('lab')
    path.write_text(json.dumps({'connector': 'body', 'source': 'mock', 'config': 'devices/second.yaml'}))
    assert profiles.read('lab')['config'] == 'devices/second.yaml'
    assert first['config'] == 'devices/first.yaml'
    for name in ('../lab', '/lab', 'lab.yaml'):
        with pytest.raises(ValueError):
            profiles.read(name)
    (folder / 'alias.yaml').symlink_to(path)
    with pytest.raises(ValueError):
        profiles.read('alias')


def test_setup_removes_legacy_switch_choice_and_preserves_other_hot_fields(tmp_path):
    from setup_helpers import helpers
    folder = tmp_path / 'policy/demo'
    folder.mkdir(parents=True)
    config = manifest()
    config['id'] = 'demo'
    config['execution']['on_connector_switch'] = 'reset'
    config['hot_reloadable'].append('execution.on_connector_switch')
    config['config_hints'] = {'settings': {'execution.on_connector_switch': {'type': 'str'}}}
    (folder / 'policy.yaml').write_text(json.dumps(config))
    template = copy.deepcopy(config)
    template['execution']['on_connector_switch'] = 'reinitialize_policy'
    template['hot_reloadable'] = ['execution.on_connector_switch']
    (folder / 'policy.yaml.example').write_text(json.dumps(template))
    changes, documents = helpers().configuration_updates(tmp_path)
    updated = documents['policy/demo/policy.yaml']
    assert 'on_connector_switch' not in updated['execution']
    assert updated['hot_reloadable'] == ['params.nested.value']
    assert 'execution.on_connector_switch' not in updated['config_hints']['settings']
    helpers().write_updates(tmp_path, changes)
    assert helpers().configuration_updates(tmp_path)[0] == []


def test_setup_keeps_direct_connector_and_creates_profiles_only_once(tmp_path):
    from setup_helpers import helpers
    direct = {'robot': {'connector': 'body'}, 'connector_directory': 'connector',
              'connectors': {'body': {'source': 'mock', 'config': 'devices/custom.yaml'}}}
    (tmp_path / 'rc.yaml').write_text(json.dumps(direct))
    (tmp_path / 'rc.yaml.example').write_text(json.dumps({'robot': {'profile': 'mock'}, 'robot_profiles_directory': 'configs/robots'}))
    folder = tmp_path / 'configs/robots'
    folder.mkdir(parents=True)
    profile = {'connector': 'body', 'source': 'mock', 'config': 'devices/default.yaml'}
    (folder / 'mock.yaml.example').write_text(json.dumps(profile))
    changes, documents = helpers().configuration_updates(tmp_path)
    assert documents['rc.yaml']['robot'] == direct['robot']
    assert documents['rc.yaml']['connectors'] == direct['connectors']
    assert documents['configs/robots/mock.yaml'] == profile
    helpers().write_updates(tmp_path, changes)
    profile['config'] = 'devices/custom.yaml'
    (folder / 'mock.yaml').write_text(json.dumps(profile))
    assert helpers().configuration_updates(tmp_path)[1]['configs/robots/mock.yaml'] == profile


def test_setup_checks_custom_profiles_without_a_template(tmp_path):
    from setup_helpers import helpers
    import importlib.util
    spec = importlib.util.spec_from_file_location('connector_setup_validation', ROOT / 'scripts/config_validation.py')
    validation = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(validation)
    folder = tmp_path / 'configs/robots'
    folder.mkdir(parents=True)
    (folder / 'custom.yaml').write_text('backend: mock\n')
    _, documents = helpers().configuration_updates(tmp_path)
    assert 'configs/robots/custom.yaml' in documents
    with pytest.raises(ValueError, match='configs/robots/custom.yaml'):
        validation.validate_documents(documents)


@pytest.mark.parametrize('key', ['on_backend_switch', 'on_connector_switch'])
@pytest.mark.parametrize('value', ['reset', 'reinitialize_policy'])
def test_retired_switch_runtime_setup_and_backup(tmp_path, key, value):
    from config_files import configuration_updates, write_updates
    from robot_control.policy_catalog import load_policy_config
    folder = tmp_path / 'policy/demo'
    folder.mkdir(parents=True)
    path = folder / 'policy.yaml'
    config = manifest()
    config['id'] = 'demo'
    config['execution'][key] = value
    setting = 'execution.' + key
    config['hot_reloadable'].append(setting)
    config['config_hints'] = {'settings': {setting: {}, 'params.nested.value': {'type': 'int'}}}
    original = json.dumps(config).encode()
    path.write_bytes(original)
    with pytest.raises(ValueError, match=key):
        validate_policy(config)
    expected = load_policy_config(path)
    assert path.read_bytes() == original
    validate_policy(expected)
    assert expected['hot_reloadable'] == ['params.nested.value']
    assert expected['config_hints']['settings'] == {'params.nested.value': {'type': 'int'}}
    changes, documents = configuration_updates(tmp_path)
    assert documents['policy/demo/policy.yaml'] == expected
    assert [target for target, _ in changes] == [path]
    path.write_bytes(original + b'\n')
    with pytest.raises(ValueError, match='changed'):
        write_updates(tmp_path, changes)
    assert path.read_bytes() == original + b'\n'
    fresh_changes, _ = configuration_updates(tmp_path)
    write_updates(tmp_path, fresh_changes)
    backup, = (tmp_path / '.setup/backups').glob('*/policy/demo/policy.yaml')
    assert backup.read_bytes() == original + b'\n'
    assert read_config(path) == expected
    assert configuration_updates(tmp_path)[0] == []


def test_invalid_old_switch_is_preserved(tmp_path):
    from config_files import configuration_updates
    folder = tmp_path / 'policy/demo'
    folder.mkdir(parents=True)
    path = folder / 'policy.yaml'
    config = manifest()
    config['execution'].update(on_connector_switch='invalid', on_backend_switch='reset')
    original = json.dumps(config).encode()
    path.write_bytes(original)
    with pytest.raises(ValueError, match='on_connector_switch'):
        configuration_updates(tmp_path)
    assert path.read_bytes() == original
