import json
from pathlib import Path
import shutil
from concurrent.futures import Future
from types import SimpleNamespace

import numpy as np
import pytest

from robot_control.tui_queries import ParentQueries, Queries


class Peer:
    def __init__(self, parent):
        self.parent = parent
        self.state = {'generation': 1}
        self.responses = []

    def request(self, method, **params):
        future = Future()
        try:
            response = self.parent.handle(method, json.loads(json.dumps(params)))
            self.responses.append((method, response))
            future.set_result(json.loads(json.dumps(response)))
        except Exception as exc:
            future.set_exception(exc)
        return future


def test_partial_camera_snapshot_delta_release_and_connector_switch():
    image = np.zeros((10, 12, 3), dtype=np.uint8)
    frame = dict(image=image, sequence=1, timestamp=1., received=2., connector_generation=1)
    frames = {'head': frame}
    parent = ParentQueries(SimpleNamespace(robot=SimpleNamespace(camera_preview_snapshot=lambda: frames)))
    peer = Peer(parent)
    child = Queries(peer, {})
    try:
        first = child.camera_preview_snapshot()
        assert list(first) == ['head']
        assert not first['head']['image'].flags.writeable
        assert not np.shares_memory(first['head']['image'], image)
        second = child.camera_preview_snapshot()
        assert second['head']['image'] is first['head']['image']
        assert peer.responses[-1][1]['images'] == {}
        frame['connector_generation'] += 1
        image.fill(11)
        assert child.camera_preview_snapshot()['head']['image'].min() == 11
        frames.clear()
        assert child.camera_preview_snapshot() == {}
        frames['left_wrist'] = frame
        active = parent.handle('query_camera', {})
        with pytest.raises(RuntimeError):
            parent.handle('query_camera', {})
        parent.handle('query_camera_release', {'lease': active['lease']})
    finally:
        parent.close()
    with pytest.raises(RuntimeError):
        parent.handle('query_camera', {})


def test_completion_rechecks_identity_before_and_after_request():
    worker = SimpleNamespace(session_id='s', context_id='1', config_version=1)
    worker.complete_path = lambda *args, **kwargs: {'items': []}
    snapshot = lambda: {'instances': {'demo-1': {'worker': worker, 'commands': {}}}}
    parent = ParentQueries(SimpleNamespace(completion_snapshot=snapshot))
    child = Queries(Peer(parent), {})
    old = child.completion_snapshot()['instances']['demo-1']['worker']
    assert old.complete_path('config', 'prefix', 1) == {'items': []}
    def mutate(*args, **kwargs):
        worker.config_version += 1
        return {'items': ['stale']}
    worker.complete_path = mutate
    with pytest.raises(RuntimeError, match='已过期'):
        old.complete_path('config', 'prefix', 1)
    worker.complete_path = lambda *args, **kwargs: pytest.fail('stale worker dispatched')
    with pytest.raises(RuntimeError, match='已过期'):
        old.complete_path('config', 'prefix', 1)


def test_monitor_json_values_and_source_discovery(tmp_path):
    controller = SimpleNamespace(
        monitor_snapshot=lambda: {'qpos': np.arange(14, dtype=np.float32), 'epos': None,
                                  'targets': {}, 'error': None})
    example = tmp_path / 'example'
    example.mkdir()
    shutil.copy(Path(__file__).resolve().parents[1] / 'policy/example/policy.yaml.example',
                example / 'policy.yaml')
    for name in ('main.py', 'compose.yaml'):
        (example / name).touch()
    peer = Peer(ParentQueries(controller))
    queries = Queries(peer, {'policy_directory': str(tmp_path)})
    assert queries.monitor_snapshot()['qpos'] == list(range(14))
    assert [(row['id'], row['valid']) for row in queries.registry.list()] == [('example', True)]
    assert [method for method, _ in peer.responses] == ['query_monitor']


def test_preview_journal_precedes_publication_and_survives_close_until_reader_exit(monkeypatch):
    from robot_control import tui_queries

    events = []
    runtime = SimpleNamespace(rc_container_id='rc-reader',
                              record_pool=lambda pool, **kw: events.append(('record', pool, kw)),
                              forget_pool=lambda pool: events.append(('forget', pool)))
    frame = dict(image=np.zeros((8, 8), dtype=np.uint8), sequence=1, timestamp=5.)
    parent = ParentQueries(SimpleNamespace(runtime=runtime, robot=SimpleNamespace(
        camera_preview_snapshot=lambda: {'head': frame})))
    publish = tui_queries.ImagePool.publish
    def observed_publish(pool, *args):
        events.append(('publish', pool.pool_id))
        return publish(pool, *args)
    monkeypatch.setattr(tui_queries.ImagePool, 'publish', observed_publish)
    try:
        reply = parent.handle('query_camera', {})
        pool_id = reply['images']['head']['pool_id']
        assert events == [('record', pool_id, {'reader_container_id': 'rc-reader'}), ('publish', pool_id)]
    finally:
        parent.close()
    assert events[-1] == ('forget', pool_id)


def test_stalled_camera_cleanup_honors_deadline_and_keeps_journal():
    from threading import Event, Thread
    import time

    entered, resume, forgotten = Event(), Event(), Event()

    def record(pool, **reader):
        entered.set()
        resume.wait(5)

    runtime = SimpleNamespace(rc_container_id='reader', record_pool=record,
                              forget_pool=lambda pool: forgotten.set())
    frame = dict(image=np.zeros((8, 8), dtype=np.uint8), sequence=1, timestamp=5.)
    parent = ParentQueries(SimpleNamespace(runtime=runtime, robot=SimpleNamespace(
        camera_preview_snapshot=lambda: {'head': frame})))

    def camera():
        with pytest.raises(RuntimeError, match='reader unavailable'):
            parent.handle('query_camera', {})

    worker = Thread(target=camera, daemon=True)
    worker.start()
    try:
        assert entered.wait(2)
        deadline = time.monotonic() + .1
        with pytest.raises(TimeoutError, match='退出期限'):
            parent.close(deadline)
        assert time.monotonic() - deadline < .5
        assert not forgotten.is_set()
    finally:
        resume.set()
        worker.join(2)
    assert forgotten.wait(2)
