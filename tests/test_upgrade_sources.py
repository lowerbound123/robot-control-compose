"""Release planning works against canonical sources without writing active configuration."""
import json
from pathlib import Path
import shutil
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from release import upgrade_sources
from robot_control.release_state import write_json, sha256
from release_helpers import bundle


def config(folder):
    write_json(folder / 'policy.yaml', dict(schema_version=3, execution=dict(mode='sync',
        call_every_actions=1, control_mode='qpos'), params={'value': 13}))
    (folder / 'compose.yaml').write_text('services: {policy: {image: sample}}\n')


def fixture(tmp_path):
    app, candidate = tmp_path / 'app', tmp_path / 'candidate'
    (app / 'policy').mkdir(parents=True)
    folder = app / 'policy/demo'
    bundle(folder)
    config(folder)
    metadata = json.loads((folder / 'bundle.json').read_text())
    metadata.update(config_schema_version=1, migration_entry='custom:migrate')
    target = candidate / 'bundles/demo'
    shutil.copytree(folder, target)
    write_json(target / 'bundle.json', metadata)
    external = tmp_path / 'remote'
    bundle(external)
    config(external)
    write_json(app / '.setup/runtime.json', dict(uid=1000, gid=1000, policy_sources={'remote':
               {'host_directory': str(external), 'client_directory':'/workspace/policy-sources/remote'}}))
    manifest = dict(artifacts={}, capabilities=['configure'], components=[{'name':'rc-policy-sdk','version':'0.20.0'},
                    {'name':'policy/demo', 'image_digest':'sha256:'+'a'*64}])
    return app, candidate, folder, external, manifest


def test_external_preflight_migration_uses_candidate_and_leaves_live_hash(tmp_path, monkeypatch):
    root, candidate, folder, external, manifest = fixture(tmp_path)
    with pytest.raises(ValueError, match='explicit compatible'):
        upgrade_sources.prepare_sources(root, candidate, manifest, [])
    before = sha256(folder / 'policy.yaml')
    def migrate(directory, spec, request, image):
        assert directory == folder and spec.migration_entry == 'custom:migrate' and image == 'sha256:' + 'a'*64
        assert request.documents['policy.yaml']['params']['value'] == 13
        return dict(config_schema_version=1, documents={'policy.yaml': {**request.documents['policy.yaml'],
                    'params':{'value': 31}}}, removed_paths=[])
    monkeypatch.setattr('policy_migrations.run_image', migrate)
    docs, report = upgrade_sources.prepare_sources(root, candidate, manifest, ['demo'])
    assert {r['source'] for r in report['sources']} == {'demo', 'remote'}
    assert docs[folder/'policy.yaml'][0] == before == sha256(folder/'policy.yaml')
    assert not (folder / 'config-state.json').exists()
    assert not any(p.is_relative_to(external) for p in docs)
    metadata = json.loads((external/'bundle.json').read_text())
    metadata['sdk_requirement'] = '>=2'
    write_json(external/'bundle.json', metadata)
    with pytest.raises(ValueError, match='candidate SDK'):
        upgrade_sources.prepare_sources(root, candidate, manifest, ['demo'])


def test_catalog_requires_release_owned_bytes_and_preserves_development_files(tmp_path):
    from robot_control.release_state import active_state
    root, candidate, folder, external, manifest = fixture(tmp_path)
    rel = Path('release/image-catalog.json')
    key = 'deployment/release/image-catalog.json'
    old = dict(catalog_version=1, components={'policy/demo':{'files':{'compose.yaml':sha256(folder/'compose.yaml')}}})
    write_json(root / rel, old)
    old_hashes = {key:sha256(root/rel),'deployment/policy/demo/compose.yaml':sha256(folder/'compose.yaml')}
    write_json(root / 'state/release-state.json', {'release_id':'old'})
    write_json(root / 'releases/old/manifest.json', {'artifacts':old_hashes})
    compose = candidate / 'deployment/policy/demo/compose.yaml'
    compose.parent.mkdir(parents=True)
    compose.write_text('services: {policy: {image: new}}')
    updated = {'files':{'compose.yaml':sha256(compose)}}
    write_json(candidate / 'deployment'/rel, {'catalog_version':1,'components':{'policy/demo':updated}})
    manifest['artifacts'] = {key:sha256(candidate/'deployment'/rel),'deployment/policy/demo/compose.yaml':sha256(compose)}
    docs = {}
    assert upgrade_sources._catalog_updates(docs,root,candidate,manifest) == {'policy/demo'}
    assert set(docs) == {root/rel, folder/'compose.yaml'}
    assert docs[folder/'compose.yaml'][1] == compose.read_bytes()
    (folder/'compose.yaml').write_text('operator-modified')
    with pytest.raises(ValueError, match='metadata changed'):
        upgrade_sources._catalog_updates({},root,candidate,manifest)


def test_setup_refuses_to_change_sources_during_upgrade(tmp_path):
    from robot_control.release_state import transaction_lock
    from setup_project import setup
    with transaction_lock(tmp_path / 'state'):
        with pytest.raises(RuntimeError, match='upgrade_in_progress'):
            setup(tmp_path, config_only=True)
    assert not (tmp_path / '.setup').exists()


@pytest.mark.parametrize('allow_external', [False, True])
@pytest.mark.parametrize('return_policy', [False, True])
def test_upgrade_journals_retired_switch_with_and_without_source_migration(tmp_path, monkeypatch, allow_external, return_policy):
    from robot_control.yaml_config import load_yaml_config
    root, candidate, folder, external, manifest = fixture(tmp_path)
    originals = {}
    for directory in (folder, external):
        path = directory / 'policy.yaml'
        value = load_yaml_config(path)
        value['execution']['on_backend_switch'] = 'reinitialize_policy'
        value['hot_reloadable'] = ['execution.on_backend_switch']
        write_json(path, value)
        originals[path] = path.read_bytes()
    monkeypatch.setattr(upgrade_sources, '_assets', lambda *a: [])

    def migrate(directory, spec, request, image):
        config = request.documents['policy.yaml']
        assert 'on_backend_switch' not in config['execution']
        config['params']['value'] = 17
        return dict(config_schema_version=1, documents={'policy.yaml': config} if return_policy else {}, removed_paths=[])

    monkeypatch.setattr('policy_migrations.run_image', migrate)
    requested = ['demo', 'remote'] if allow_external else ['demo']
    changes, _ = upgrade_sources.prepare_sources(root, candidate, manifest, requested)
    for path, original in originals.items():
        if path.parent == external and not allow_external:
            assert not any(p.is_relative_to(external) for p in changes)
            assert path.read_bytes() == original
            continue
        expected, content = changes[path]
        assert path.read_bytes() == original and sha256(path) == expected
        assert b'on_backend_switch' not in content
        assert (b'17' in content) == (path.parent == folder and return_policy)
