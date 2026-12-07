from dataclasses import replace
from pathlib import Path

import pytest

from rc_policy_sdk.bundle import load_bundle, validate_bundle

EXAMPLE = Path(__file__).resolve().parents[1] / 'policy/example'


def test_example_bundle_is_identified_by_source():
    spec = load_bundle(EXAMPLE)
    validate_bundle(spec, directory=EXAMPLE)
    assert spec.source_id == EXAMPLE.name


@pytest.mark.parametrize('invalid', [
    {'bundle_version': 1}, {'bundle_version': True}, {'source_id': 'other'},
    {'entry_class': 'initialize'}, {'policy_api_version': 1}, {'policy_api_version': True},
    {'contract_entry': '../scripts/check.py:build_case'},
    {'image_policy_root': 'workspace/policy'},
    {'config_schema_version': -1}, {'required_capabilities': ('two', 'two')},
])
def test_rejects_incompatible_or_escaping_bundle(invalid):
    with pytest.raises(ValueError):
        validate_bundle(replace(load_bundle(EXAMPLE), **invalid), directory=EXAMPLE)


def test_static_check_catches_nonlocal_builds_and_accepts_flat_local_modules(tmp_path):
    import shutil
    import importlib.util

    checker = EXAMPLE.parents[1] / 'scripts/release/check_policy.py'
    definition = importlib.util.spec_from_file_location('bundle_check', checker)
    module = importlib.util.module_from_spec(definition)
    definition.loader.exec_module(module)
    directory = tmp_path / 'example'
    shutil.copytree(EXAMPLE, directory)
    (directory / 'rc_flat_helper.py').write_text('class FlatPolicy: pass\n')
    exported = 'from rc_flat_helper import FlatPolicy as Policy\n'
    (directory / 'main.py').write_text(exported)
    assert module.static_check(directory).source_id == 'example'
    (directory / 'main.py').write_text('from rc_unrelated_policy import value')
    with pytest.raises(ValueError, match='main.py.*rc_unrelated_policy'):
        module.static_check(directory)
    (directory / 'main.py').write_text(exported)
    (directory / 'Dockerfile').write_text('FROM scratch\nCOPY ../private.py /\n')
    with pytest.raises(ValueError, match='nonlocal build input'):
        module.static_check(directory)


def checker():
    import importlib.util
    path = EXAMPLE.parents[1] / 'scripts/release/check_policy.py'
    spec = importlib.util.spec_from_file_location('class_bundle_check', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize('source,message', [
    ('def initialize(config): pass\n', 'legacy function'),
    ('from package import Old\nPolicy = Old()\n', 'class, not an instance'),
    ('Policy = 2\n', 'class, not an instance'),
    ('from package import Value\n', 'must export Policy'),
    ('class Policy:\n    API_VERSION = 1\n', 'API_VERSION must be 2'),
    ('class Policy:\n    API_VERSION = True\n', 'API_VERSION must be 2'),
])
def test_static_class_declaration_rejects_legacy_or_instance_exports(tmp_path, source, message):
    path = tmp_path / 'main.py'
    path.write_text(source)
    with pytest.raises(ValueError, match=message):
        checker().check_class_entry(path)


@pytest.mark.parametrize('source', [
    'from deliberately_missing_model_package import ModelPolicy as Policy\n',
    'from deliberately_missing_model_package import ModelPolicy\nPolicy = ModelPolicy\n',
    'class Policy:\n    API_VERSION = 2\n',
])
def test_static_class_check_does_not_import_business_code(tmp_path, source):
    path = tmp_path / 'main.py'
    path.write_text(source + "raise RuntimeError('static check executed business code')\n")
    checker().check_class_entry(path)


@pytest.mark.parametrize('level', ['direct', 'ipc'])
def test_selected_contract_level_reaches_isolated_sdk_runner(tmp_path, monkeypatch, level):
    import shutil
    import subprocess
    import sys

    module = checker()
    invocations = []
    monkeypatch.setattr(module, 'copy_for_callbacks', lambda source, target: shutil.copytree(source, target))
    def run(command, **kwargs):
        invocations.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0)
    monkeypatch.setattr(module.subprocess, 'run', run)
    monkeypatch.setenv('PYTHONPATH', str(EXAMPLE.parents[1]))
    module.main(['--path', str(EXAMPLE), '--level', level, '--python', sys.executable])
    command, options = invocations[0]
    assert command[1:4] == ['-I', '-m', 'rc_policy_sdk.testing']
    assert command[command.index('--mode') + 1] == level
    assert 'PYTHONPATH' not in options['env'] and 'PYTHONHOME' not in options['env']
    assert options['cwd'] != str(EXAMPLE.parents[1])


def test_release_boundary_keeps_all_bundles_and_installs_consistent():
    import json
    import re
    from packaging.specifiers import SpecifierSet

    root = EXAMPLE.parents[1]
    for folder in sorted((root / 'policy').iterdir()):
        if not (folder / 'bundle.json').is_file():
            continue
        bundle = load_bundle(folder)
        assert bundle.bundle_version == bundle.policy_api_version == 2
        assert bundle.entry_class == 'Policy'
        assert '0.20.0' in SpecifierSet(bundle.sdk_requirement)
        assert '0.19.0' not in SpecifierSet(bundle.sdk_requirement)
        if (folder / 'Dockerfile').is_file():
            assert re.search(r'rc-policy-sdk\[host\]==0\.20\.0', (folder / 'Dockerfile').read_text())
    schema = json.loads((root / 'schemas/policy-bundle-v2.schema.json').read_text())
    assert schema['properties']['bundle_version']['const'] == 2
    assert schema['properties']['policy_api_version']['const'] == 2
    release = json.loads((root / 'release/manifest.schema.json').read_text())
    assert release['properties']['config_schema']['const'] == 3
    assert release['properties']['bundle_version']['const'] == 2
