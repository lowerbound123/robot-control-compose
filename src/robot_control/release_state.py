"""Persistent, restartable configuration transactions for one deployment."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import uuid


def checked(path):
    path = Path(path).absolute()
    if '..' in path.parts or any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError(f'symlink or traversal in release path: {path}')
    return path


def safe_name(value):
    if not isinstance(value, str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}', value):
        raise ValueError('invalid release or transaction identifier')
    return value


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write(path, content):
    path = checked(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        try:
            tmp.write(content)
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp.close()
            os.replace(tmp.name, path)
            sync_directory(path.parent)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def write_json(path, value):
    atomic_write(path, (json.dumps(value, sort_keys=True, indent=2) + '\n').encode())


def read_json(path):
    return json.loads(checked(path).read_bytes())


def sha256(path):
    path = checked(path)
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def active_state(root):
    path = checked(Path(root) / 'release-state.json')
    return read_json(path) if path.exists() else None


def pending(root):
    path = checked(Path(root) / 'pending.json')
    return safe_name(read_json(path)['transaction']) if path.exists() else None


def assert_writable(root=None):
    root = root or os.environ.get('RC_RELEASE_STATE_ROOT')
    if root and pending(root):
        raise RuntimeError('upgrade_in_progress')


@contextmanager
def transaction_lock(root):
    root = checked(root)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with checked(root / 'upgrade.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('upgrade_in_progress') from None
        yield


class UpgradeTransaction:
    def __init__(self, root):
        self.root = checked(root)

    def directory(self, tx):
        return checked(self.root / 'upgrades' / safe_name(tx))

    def journal(self, tx):
        return read_json(self.directory(tx) / 'journal.json')

    def _update(self, tx, journal, stage):
        journal['stage'] = stage
        write_json(self.directory(tx) / 'journal.json', journal)

    def _require(self, tx, *stages):
        journal = self.journal(tx)
        if pending(self.root) != tx or journal['stage'] not in stages:
            raise RuntimeError('transaction requires ' + ' or '.join(stages))
        return journal

    def preview(self, documents):
        rows = []
        for file, (before, candidate) in documents.items():
            file = checked(file)
            if sha256(file) != before:
                raise ValueError(f'configuration changed: {file}')
            after = hashlib.sha256(candidate).hexdigest() if candidate is not None else None
            rows.append(dict(path=str(file), before=before, after=after))
        return rows

    def prepare(self, release, documents, *, overrides, previous):
        assert_writable(self.root)
        if active_state(self.root) != previous:
            raise ValueError('active release changed')
        rows = self.preview(documents)
        safe_name(release)
        tx = uuid.uuid4().hex
        folder = self.directory(tx)
        folder.mkdir(parents=True, mode=0o700)
        for i, (file, (_, candidate)) in enumerate(documents.items()):
            row = rows[i]
            if row['before'] is not None:
                before = checked(file).read_bytes()
                if hashlib.sha256(before).hexdigest() != row['before']:
                    raise ValueError(f'configuration changed: {file}')
                atomic_write(folder / 'before' / str(i), before)
            if candidate is not None:
                atomic_write(folder / 'candidate' / str(i), candidate)
        self._update(tx, dict(transaction=tx, previous=previous, release_id=release,
                               files=rows, development_overrides=overrides), 'PREPARED')
        for directory in (folder, folder.parent, self.root):
            sync_directory(directory)
        write_json(self.root / 'pending.json', {'transaction': tx})
        return tx

    def quiesced(self, tx):
        self._update(tx, self._require(tx, 'PREPARED', 'QUIESCED'), 'QUIESCED')

    def _files(self, tx, journal, *, restore=False):
        source, target, storage = ('after', 'before', 'before') if restore else ('before', 'after', 'candidate')
        for i, row in enumerate(journal['files']):
            path = checked(row['path'])
            actual = sha256(path)
            if actual != row[target]:
                if actual != row[source]:
                    raise ValueError(f'configuration changed: {path}')
                if row[target] is None:
                    path.unlink()
                    sync_directory(path.parent)
                else:
                    content = checked(self.directory(tx) / storage / str(i)).read_bytes()
                    if hashlib.sha256(content).hexdigest() != row[target]:
                        raise ValueError(f'damaged transaction copy: {path}')
                    atomic_write(path, content)
            row['installed'] = target
            self._update(tx, journal, journal['stage'])

    def commit(self, tx):
        journal = self._require(tx, 'QUIESCED', 'CONFIG_COMMITTED')
        self._files(tx, journal)
        self._update(tx, journal, 'CONFIG_COMMITTED')

    def activate(self, tx):
        journal = self._require(tx, 'CONFIG_COMMITTED', 'ACTIVATED')
        for row in journal['files']:
            if sha256(row['path']) != row['after']:
                raise ValueError(f"configuration changed: {row['path']}")
        write_json(self.root / 'release-state.json', dict(release_id=journal['release_id'], transaction=tx,
            configuration_hashes={r['path']: r['after'] for r in journal['files']},
            development_overrides=journal['development_overrides']))
        self._update(tx, journal, 'ACTIVATED')

    def verified(self, tx):
        journal = self._require(tx, 'ACTIVATED', 'VERIFIED', 'RESTORED', 'ROLLED_BACK')
        stage = 'ROLLED_BACK' if journal['stage'] in ('RESTORED', 'ROLLED_BACK') else 'VERIFIED'
        self._update(tx, journal, stage)
        checked(self.root / 'pending.json').unlink()
        sync_directory(self.root)

    def begin_rollback(self, tx):
        journal = self.journal(tx)
        owner = pending(self.root)
        if owner is None:
            active = active_state(self.root)
            if not active or active.get('transaction') != tx or journal['stage'] != 'VERIFIED':
                raise ValueError('transaction is not the current release')
            write_json(self.root / 'pending.json', {'transaction': tx})
        elif owner != tx:
            raise RuntimeError('another upgrade_in_progress')
        self._update(tx, journal, 'ROLLBACK_PENDING')

    def rollback_quiesced(self, tx):
        self._update(tx, self._require(tx, 'ROLLBACK_PENDING'), 'ROLLBACK_QUIESCED')

    def restore(self, tx):
        journal = self._require(tx, 'ROLLBACK_QUIESCED', 'RESTORED')
        self._files(tx, journal, restore=True)
        if journal['previous'] is None:
            checked(self.root / 'release-state.json').unlink(missing_ok=True)
            sync_directory(self.root)
        else:
            write_json(self.root / 'release-state.json', journal['previous'])
        self._update(tx, journal, 'RESTORED')


def startup_gate(stop):
    """A verification boot may initialize and report health, but cannot publish."""
    root = os.environ.get('RC_RELEASE_STATE_ROOT')
    if not root:
        return None
    gate = threading.Event()
    active = active_state(root)
    manifest = os.environ.get('RC_RELEASE_MANIFEST')
    identity = read_json(manifest)['release_id'] if manifest else None
    if (active or {}).get('release_id') != identity:
        raise RuntimeError('mounted release does not match active release')
    tx = pending(root)
    if not tx:
        gate.set()
        return gate
    journal = UpgradeTransaction(root).journal(tx)
    if journal['stage'] not in ('ACTIVATED', 'RESTORED', 'VERIFIED', 'ROLLED_BACK'):
        raise RuntimeError('upgrade_in_progress: recover configuration before startup')

    def await_verification():
        while not stop.wait(.1):
            if not pending(root) and active_state(root) == active:
                gate.set()
                return

    threading.Thread(target=await_verification, name='release-verification', daemon=True).start()
    return gate
