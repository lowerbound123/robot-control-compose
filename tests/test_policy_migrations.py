import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from config_files import configuration_updates, write_updates
from robot_control.policy_sources import resolve_policy_sources
from robot_control.yaml_config import load_yaml_config
from test_deployment_modes import bundle


def setup_source(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    folder = tmp_path / 'demo'
    bundle(folder)
    config = {'schema_version': 3, 'execution': {'control_mode':'qpos','mode':'sync','call_every_actions':1},
              'params': {'old': 'operator'}}
    (folder / 'policy.yaml').write_text('# retained\n' + json.dumps(config))
    (folder / 'model.json').write_text('{"size":3}')
    (folder / 'provider.yaml.example').write_text('enabled: true\n')
    (folder / 'provider.yaml').write_text('enabled: false\n')
    path = folder / 'bundle.json'
    meta = json.loads(path.read_text())
    meta.update(migration_entry='v:migrate', config_schema_version=1)
    path.write_text(json.dumps(meta))
    return root, folder, resolve_policy_sources(root / 'policy', {'demo': str(folder)}, {})


def migrate(directory, spec, request):
    assert (request.from_version, request.to_version) == (0, 1)
    assert set(request.expected_hashes) == {'policy.yaml','model.json','provider.yaml'}
    config = request.documents['policy.yaml']
    config['params']['new'] = config['params'].pop('old')
    return dict(config_schema_version=1, documents={'policy.yaml': config, 'model.json': {'size': 4}},
                removed_paths=['provider.yaml'])


def test_migration_private_state_ownership_and_idempotence(tmp_path):
    root, folder, sources = setup_source(tmp_path)
    changes, _ = configuration_updates(root, sources=sources, migration_runner=migrate)
    assert load_yaml_config(folder / 'policy.yaml')['params'] == {'old':'operator'}
    write_updates(root, changes, source_directories=[folder])
    assert load_yaml_config(folder / 'policy.yaml')['params'] == {'new':'operator'}
    assert '# retained' in (folder / 'policy.yaml').read_text()
    assert not (folder / 'provider.yaml').exists()
    assert json.loads((folder / 'model.json').read_text()) == {'size':4}
    assert next((root / '.setup/backups').glob('*/external/demo/provider.yaml')).is_file()
    assert configuration_updates(root, sources=sources, migration_runner=lambda *a: pytest.fail('reran migration'))[0] == []


def test_rejects_hash_conflicts_and_undeclared_outputs(tmp_path):
    root, folder, sources = setup_source(tmp_path)
    changes, _ = configuration_updates(root, sources=sources, migration_runner=migrate)
    (folder / 'model.json').write_text('{"size":8}')
    with pytest.raises(ValueError, match='changed'):
        write_updates(root, changes, source_directories=[folder])
    assert not (folder / 'config-state.json').exists()
    for path in ('../app.yaml','main.py','/tmp/data'):
        def bad(*_):
            return dict(config_schema_version=1, documents={path:{}}, removed_paths=[])
        with pytest.raises(ValueError, match='invalid configuration change'):
            configuration_updates(root, sources=sources, migration_runner=bad)

@pytest.mark.parametrize('protected', ['compose.yaml', 'compose.dev.yaml', 'docker-compose.yml',
    'bundle.json', 'SOURCE_MANIFEST.json', 'config-state.json', 'image-catalog.json',
    'release/manifest.json', '.setup/runtime.json', 'src/rc_x/defaults.yaml', 'package.json'])
def test_template_cannot_authorize_mutating_metadata(tmp_path, protected):
    from policy_migrations import managed_files
    root, folder, sources = setup_source(tmp_path)
    template = folder / (protected + '.example')
    template.parent.mkdir(parents=True, exist_ok=True)
    template.write_text('{}')
    assert folder / protected not in set(managed_files(folder))
    def bad(directory, spec, request):
        assert protected not in request.expected_hashes
        return dict(config_schema_version=1, documents={protected:{}}, removed_paths=[])
    with pytest.raises(ValueError, match='invalid configuration change'):
        configuration_updates(root, sources=sources, migration_runner=bad)
    from release.upgrade import configuration_plan
    from robot_control.release_state import write_json
    write_json(root / '.setup/runtime.json', dict(policy_sources={'demo': {'host_directory': str(folder)}}))
    with pytest.raises(ValueError, match='invalid managed configuration path'):
        configuration_plan(root, ['demo:' + protected + '=-'])
