from test_release_upgrade import staged
from robot_control.release_state import sha256, active_state
import pytest


def test_rollback_requires_quiescence_and_preserves_concurrent_edit(tmp_path):
    config, upgrades = staged(tmp_path)
    with pytest.raises(ValueError, match='symlink'):
        link = tmp_path / 'link'
        link.symlink_to(config)
        upgrades.prepare('r2', {link: (sha256(config), b'x')}, overrides=[], previous=None)
    original = dict(release_id='r1', transaction='prior')
    from robot_control.release_state import write_json
    write_json(upgrades.root / 'release-state.json', original)
    t = upgrades.prepare('r2', {config: (sha256(config), b'new')}, overrides=[], previous=original)
    upgrades.quiesced(t)
    upgrades.commit(t)
    upgrades.activate(t)
    upgrades.begin_rollback(t)
    with pytest.raises(RuntimeError, match='ROLLBACK_QUIESCED'):
        upgrades.restore(t)
    upgrades.rollback_quiesced(t)
    config.write_bytes(b'edited')
    with pytest.raises(ValueError, match='changed'):
        upgrades.restore(t)
    config.write_bytes(b'new')
    upgrades.restore(t)
    assert active_state(upgrades.root)['release_id'] == 'r1'
    assert config.read_bytes() == b'old\n'


def test_catalog_mount_survives_canonical_inode_replacement(tmp_path):
    import hashlib
    import json
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts/release'))
    from upgrade import pin_catalog
    release = {'release_id': 'r1', 'artifacts': {
        'deployment/release/image-catalog.json': hashlib.sha256(b'original').hexdigest()}}
    marker = tmp_path / 'release/image-catalog.json'
    marker.parent.mkdir()
    marker.write_bytes(b'original')
    pin_catalog(tmp_path, release, marker)
    folder = tmp_path / 'state/catalogs/r1'
    override = json.loads((folder / 'mount.json').read_text())
    volume, = override['services']['robot-control']['volumes']
    assert volume['target'] == '/workspace/release/image-catalog.json'
    assert volume['read_only']
    marker.unlink()
    marker.write_bytes(b'candidate')
    assert Path(volume['source']).read_bytes() == b'original'
