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
    {'bundle_version': 2}, {'bundle_version': True}, {'source_id': 'other'},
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
    (directory / 'rc_flat_helper.py').write_text('value = 1')
    (directory / 'main.py').write_text('from rc_flat_helper import value')
    assert module.static_check(directory).source_id == 'example'
    (directory / 'main.py').write_text('from rc_unrelated_policy import value')
    with pytest.raises(ValueError, match='main.py.*rc_unrelated_policy'):
        module.static_check(directory)
    (directory / 'main.py').write_text('from rc_flat_helper import value')
    (directory / 'Dockerfile').write_text('FROM scratch\nCOPY ../private.py /\n')
    with pytest.raises(ValueError, match='nonlocal build input'):
        module.static_check(directory)
