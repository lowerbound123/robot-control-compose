from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts/release'))


def test_bundle_inventory_excludes_private_and_unrelated_files(tmp_path):
    from build_release import copy_bundle
    source = tmp_path / 'example'
    source.mkdir()
    for name in ('LICENSE.md', 'main.py', 'policy.yaml.example', 'policy.yaml', 'deployment.env', 'secret.key',
                 'model.safetensors', '.env', 'private.local.py'):
        (source / name).write_text(name)
    target = tmp_path / 'output'
    copy_bundle(source, target)
    assert sorted(p.name for p in target.iterdir()) == ['LICENSE.md', 'main.py', 'policy.yaml.example']


def test_no_symlink_in_distribution(tmp_path):
    import pytest
    from build_release import copy_bundle
    source = tmp_path / 'example'
    source.mkdir()
    (source / 'main.py').symlink_to(__file__)
    with pytest.raises(ValueError, match='symlink'):
        copy_bundle(source, tmp_path / 'output')


def test_core_catalog_contains_only_metadata_and_private_config_templates(tmp_path, monkeypatch):
    import json
    import build_release

    output = tmp_path / 'candidate'
    monkeypatch.setattr(build_release, 'build_wheels', lambda *_args, **_kwargs: [])
    build_release.assemble(output, tmp_path / 'work')
    components = [{'name': name, 'image_digest': 'sha256:' + char * 64} for name, char in
                  [('policy/hold', 'a'), ('policy/example', 'b'), ('connector/mock', 'c')]]
    build_release.write_image_catalog(output, components)
    deploy = output / 'deployment'
    for component in components:
        kind, source = component['name'].split('/')
        directory = deploy / kind / source
        assert not list(directory.rglob('*.py'))
        assert not (directory / 'Dockerfile').exists()
        service = json.loads((directory / 'compose.yaml').read_text())['services'][kind]
        assert service == {'image': component['image_digest'], 'restart': 'no'}
        if kind == 'policy':
            assert (output / 'bundles' / source / 'tests/contract_case.py').is_file()
            assert (output / 'bundles' / source / 'main.py').is_file()
            assert 'RC_RELEASE_DEV_DIR' in (directory / 'compose.dev.yaml').read_text()
        else:
            assert (output / 'connector-bundles' / source / 'main.py').is_file()
    for source in build_release.CORE:
        original = (ROOT / 'policy' / source / 'LICENSE.md').read_bytes()
        assert (output / 'bundles' / source / 'LICENSE.md').read_bytes() == original
        assert (deploy / 'policy' / source / 'LICENSE.md').read_bytes() == original
    index = json.loads((deploy / 'release/image-catalog.json').read_text())
    assert set(index['components']) == {part['name'] for part in components}
