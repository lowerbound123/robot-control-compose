"""Descriptor counts and controller lock ownership at public query entry points."""
import json
import shutil
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from controller_helpers import ready
from mcp_helpers import query

from robot_control import policy_catalog


def write_chain(root, name, members):
    directory = root / name
    directory.mkdir()
    (directory / 'policy.yaml').write_text(json.dumps({
        'schema_version': 3, 'kind': 'chain', 'policies': members}))


def observe_reads(monkeypatch, rc):
    original = policy_catalog.read_descriptor
    reads = Counter()

    def observed(directory):
        assert not rc._lock._is_owned(), 'descriptor read with the controller lock'
        assert threading.current_thread() is not rc._thread, 'descriptor read on control loop'
        reads[Path(directory).name] += 1
        return original(directory)

    monkeypatch.setattr(policy_catalog, 'read_descriptor', observed)
    return reads


def test_catalog_counts_through_public_queries_and_submissions(setup_controller, monkeypatch):
    rc, _, _ = setup_controller
    ready(rc)
    root = rc.registry.directory
    names = ['first', 'second']
    for index in range(14):
        name = f'source_{index}'
        shutil.copytree(root / 'second', root / name)
        path = root / name / 'policy.yaml'
        manifest = json.loads(path.read_text())
        manifest['id'] = name
        path.write_text(json.dumps(manifest))
        names.append(name)
    write_chain(root, 'repeat', ['second', 'second'])
    reads = observe_reads(monkeypatch, rc)
    opened = Counter()
    open_path = Path.open

    def count_manifest_open(path, *args, **kwargs):
        if path.name == 'policy.yaml':
            opened[path.parent.name] += 1
        return open_path(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'open', count_manifest_open)
    view = rc.policy_capabilities()
    assert len(view['policies']) == 16 and len(view['chains']) == 1
    once = Counter([*names, 'repeat'])
    assert reads == opened == once

    for get, expected in [
        (lambda: rc.query('policy list'), once),
        (lambda: rc.get_operation(rc.submit('policy list'))['result'], once),
        (lambda: rc.query('policy help repeat'), Counter(['second', 'repeat'])),
        (lambda: rc.get_operation(rc.submit('policy help repeat'))['result'], Counter(['second', 'repeat'])),
        (lambda: rc.local_help('second'), Counter(['second'])),
        (lambda: rc.query('help'), Counter()),
        (lambda: rc.get_operation(rc.submit('help'))['result'], Counter()),
    ]:
        reads.clear()
        assert get()
        assert reads == expected

    path = root / 'second/policy.yaml'
    path.write_text('{')
    reads.clear()
    view = rc.policy_capabilities()
    assert reads == once
    assert {row['policy_id'] for row in view['errors']} == {'second', 'repeat'}
    assert len(view['policies']) == 15
    with pytest.raises(ValueError, match='.+'):
        rc.policy_capabilities('repeat')


def test_switch_commits_while_capability_read_waits(setup_controller, monkeypatch):
    rc, _, _ = setup_controller
    ready(rc)
    started, release = threading.Event(), threading.Event()
    original = policy_catalog.read_descriptor

    def slow(directory):
        started.set()
        assert release.wait(5)
        return original(directory)

    monkeypatch.setattr(policy_catalog, 'read_descriptor', slow)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(rc.policy_capabilities)
        try:
            assert started.wait(2)
            switched = rc.submit('policy switch second')
            assert rc.wait_operation(switched, 3)['status'] == 'succeeded'
        finally:
            release.set()
        rows = future.result(3)['policies']
    assert [(row['instance_id'], row['loaded']) for row in rows] == [('second', True), (None, False)]


def test_batch_read_keeps_control_loop_available_and_local_interrupts_tail(setup_controller, monkeypatch):
    rc, _, _ = setup_controller
    ready(rc)
    started, release = threading.Event(), threading.Event()
    original = policy_catalog.read_descriptor

    def slow(directory):
        assert not rc._lock._is_owned() and threading.current_thread() is not rc._thread
        started.set()
        assert release.wait(5)
        return original(directory)

    monkeypatch.setattr(policy_catalog, 'read_descriptor', slow)
    batch = rc.submit_tui_batch('policy help second\npolicy switch second')
    try:
        assert started.wait(2)
        assert rc.get_operation(rc.submit('status'))['status'] == 'succeeded'
    finally:
        release.set()
    reply = rc.wait_operation(batch, 3)
    assert reply['status'] == 'cancelled'
    assert [step['status'] for step in reply['result']['steps']] == ['succeeded', 'cancelled']
    assert rc.status()['policy'] == 'first'


def test_mcp_catalog_queries_read_once_outside_controller_lock(example_rc, example_mcp, monkeypatch):
    reads = observe_reads(monkeypatch, example_rc)
    for name, args in [('policy_commands', {'policy_id': 'example'}), ('help', {'policy_id': 'example'}),
                       ('command', {'line': 'policy help example'}), ('policies', {})]:
        reads.clear()
        assert query(example_mcp, name, **args)
        assert reads['example'] == 1 and max(reads.values()) == 1


def test_catalog_submission_cannot_create_receipt_after_shutdown(setup_controller, monkeypatch):
    rc, _, _ = setup_controller
    ready(rc)
    arrived, allow = threading.Event(), threading.Event()
    lock = rc._lock

    class AdmissionLock:
        def __enter__(self):
            if threading.current_thread().name.startswith('late-query'):
                arrived.set()
                assert allow.wait(5)
            return lock.__enter__()

        def __exit__(self, *args):
            return lock.__exit__(*args)

    monkeypatch.setattr(rc, '_lock', AdmissionLock())
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix='late-query') as pool:
        late = pool.submit(rc.submit, 'policy list', origin='mcp')
        try:
            assert arrived.wait(2)
            rc.submit('exit')
            assert rc.done.wait(3)
        finally:
            allow.set()
        with pytest.raises(RuntimeError, match='controller is stopped'):
            late.result(2)
    assert rc.submit('exit') is None


@pytest.mark.parametrize('failed_start', [False, True])
def test_open_catalog_receipt_settles_if_controller_never_starts(setup_controller, monkeypatch, failed_start):
    rc, _, _ = setup_controller
    arrived, allow = threading.Event(), threading.Event()
    original = rc.registry.catalog_snapshot
    created = rc.operations.create
    receipts = []

    def capture(*args, **kwargs):
        identity = created(*args, **kwargs)
        receipts.append(identity)
        return identity

    def paused(*args):
        arrived.set()
        assert allow.wait(5)
        return original(*args)

    def fail_start():
        raise RuntimeError('test startup failure')

    monkeypatch.setattr(rc.operations, 'create', capture)
    monkeypatch.setattr(rc.registry, 'catalog_snapshot', paused)
    with ThreadPoolExecutor(max_workers=1) as pool:
        reading = pool.submit(rc.submit, 'policy list', origin='mcp')
        try:
            assert arrived.wait(2)
            if failed_start:
                monkeypatch.setattr('robot_control.controller.prepare_control_threads', fail_start)
                with pytest.raises(RuntimeError, match='test startup failure'):
                    rc.start()
            else:
                rc.close_unstarted()
            assert rc.get_operation(receipts[0])['status'] == 'cancelled'
        finally:
            allow.set()
        assert reading.result(3) == receipts[0]
    assert rc.get_operation(receipts[0])['status'] == 'cancelled'
