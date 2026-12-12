import json
from pathlib import Path

import pytest
from chain_controller_helpers import native_controller as native_controller, operation
from setup_helpers import plugin

from robot_control.config import PolicyRegistry
from robot_control.policy_sources import resolve_policy_sources
from robot_control.runtime_spec import map_host_path


def test_external_snapshot_repeated_members_and_save(tmp_path):
    default = tmp_path / 'app/policies'
    plugin(default, 'local')
    external = plugin(tmp_path / 'with space', 'remote')
    chain = default / 'mixed'
    chain.mkdir()
    (chain / 'policy.yaml').write_text(json.dumps(dict(schema_version=3, kind='chain', policies=['remote', 'local', 'remote'])))
    sources = resolve_policy_sources(default, {'remote': str(external)}, {})
    registry = PolicyRegistry(default, sources=sources)
    assert all(row['valid'] for row in registry.list())
    a, _, b = registry.snapshot('mixed').members
    assert [a.instance_id, b.instance_id] == ['remote-0', 'remote-1']
    a.config['params']['x'] = 2
    assert registry.save_record(a) == external / 'policy.yaml'
    assert b.config['params'] == {}
    assert registry.snapshot('remote').config['params'] == {'x': 2}


def test_host_client_paths_and_registration_conflict(tmp_path):
    default = tmp_path / 'work/policy'
    visible = plugin(tmp_path / 'external', 'one')
    context = dict(client_root=str(tmp_path / 'work'), host_root='/host/repo',
                   policy_sources={'one': dict(host_directory='/host/extra/one', client_directory=str(visible))})
    sources = resolve_policy_sources(default, {'one': '/host/extra/one'}, context)
    assert sources['one'].host_directory == Path('/host/extra/one')
    assert sources['one'].client_directory == visible
    assert map_host_path('data/file', visible, context) == '/host/extra/one/data/file'
    plugin(default, 'one')
    with pytest.raises(ValueError, match='duplicate'):
        resolve_policy_sources(default, {'one': '/host/extra/one'}, context)


def test_refuses_missing_mismatched_symlink_or_changed_source(tmp_path):
    folder = plugin(tmp_path / 'external', 'one')
    default = tmp_path / 'default'
    for value in (folder.parent / 'missing/one', folder.parent):
        with pytest.raises(ValueError):
            resolve_policy_sources(default, {'one': str(value)}, {})
    alias = tmp_path / 'other' / 'one'
    alias.parent.mkdir()
    alias.symlink_to(folder, target_is_directory=True)
    with pytest.raises(ValueError, match='symlink'):
        resolve_policy_sources(default, {'one': str(alias)}, {})
    registry = PolicyRegistry(default, sources=resolve_policy_sources(default, {'one': str(folder)}, {}))
    record = registry.get('one')
    folder.rename(folder.with_name('old'))
    folder.symlink_to(folder.with_name('old'), target_is_directory=True)
    with pytest.raises(ValueError, match='symlink'):
        registry.save_record(record)

@pytest.mark.parametrize('native_controller', ['external_a'], indirect=True)
def test_live_external_occurrence_reload_and_save(native_controller):
    controller, children, root = native_controller
    original = controller._worker
    peer = original.member_workers()['a-1']
    assert [m.instance_id for m in original.record.members] == ['a-0', 'b', 'a-1']
    operation(controller, controller.submit('policy a-0 change 6'))
    operation(controller, controller.submit('policy a-0 config save'))
    assert controller._worker.member_workers()['a-1'] is peer
    assert controller._worker.record.members[-1].config['params']['value'] == 1
    from robot_control.yaml_config import load_yaml_config
    assert load_yaml_config(root / 'external policies/a/policy.yaml')['params']['value'] == 6
    assert not (root / 'policy/a').exists()
