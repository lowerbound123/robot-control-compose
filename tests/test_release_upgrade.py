import json
from pathlib import Path

import pytest
from robot_control.release_state import UpgradeTransaction, sha256, active_state, assert_writable


def staged(root):
    config = root / 'policy' / 'demo' / 'policy.yaml'
    config.parent.mkdir(parents=True)
    config.write_bytes(b'old\n')
    return config, UpgradeTransaction(root / 'state')


def test_plan_and_interrupted_commit(tmp_path):
    config, upgrades = staged(tmp_path)
    items = {config: (sha256(config), b'new\n')}
    plan = upgrades.preview(items)
    assert plan[0]['before'] != plan[0]['after'] and config.read_bytes() == b'old\n'
    assert not upgrades.root.exists()
    transaction = upgrades.prepare('r2', items, overrides=['demo'], previous=None)
    with pytest.raises(RuntimeError, match='upgrade_in_progress'):
        assert_writable(upgrades.root)
    with pytest.raises(RuntimeError, match='QUIESCED'):
        upgrades.commit(transaction)
    upgrades.quiesced(transaction)
    config.write_bytes(b'new\n')  # interrupted after atomic file write, before journal advance
    upgrades.commit(transaction)
    upgrades.activate(transaction)
    assert active_state(upgrades.root)['release_id'] == 'r2'
    upgrades.verified(transaction)
    assert_writable(upgrades.root)


def test_external_edit_blocks_upgrade(tmp_path):
    config, upgrades = staged(tmp_path)
    transaction = upgrades.prepare('r2', {config: (sha256(config), b'new')}, overrides=[], previous=None)
    upgrades.quiesced(transaction)
    config.write_bytes(b'manual')
    with pytest.raises(ValueError, match='changed'):
        upgrades.commit(transaction)
    assert config.read_bytes() == b'manual' and active_state(upgrades.root) is None
