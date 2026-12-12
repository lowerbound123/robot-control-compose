"""Feedback age and complete camera sets at the RC observation boundary."""
from contextlib import nullcontext
from types import SimpleNamespace

import numpy as np
import pytest

from robot_control import connector, controller
from robot_control.buffer import ActionBuffer
from robot_control.connector import ConnectorRobot, ConnectorUnavailable, ImagesPending
from robot_control.controller import RobotController
from robot_control.performance import PerformanceLogger
from robot_control.telemetry import CAMERAS


@pytest.fixture
def proxy(tmp_path, monkeypatch):
    clock = SimpleNamespace(now=100.)
    monkeypatch.setattr(connector, 'time', SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(connector, 'map_images', nullcontext)
    robot = ConnectorRobot({'robot': {'connector': 'body'}, 'connector_directory': 'connector',
        'connectors': {'body': {'source': 'mock', 'config': 'device.yaml'}}}, tmp_path)
    robot.config = {'feedback_timeout_s': .25, 'camera_timeout_s': 1.,
                    'camera_topics': {'head': 'head', 'left_wrist': 'left_wrist'}}
    robot.client = SimpleNamespace(failure=None, get_state=lambda *a, **kw: {
        'state': {'feedback_age_s': {'left': .15, 'right': .01}}, 'state_error': None})
    return robot, clock


def test_feedback_age_includes_state_rpc_and_cache_wait_without_accumulating(proxy):
    robot, clock = proxy
    robot.config['camera_topics'] = {}
    response = robot.client.get_state()

    def delayed_state(*args, **kwargs):
        clock.now += delay
        return response

    robot.client.get_state = delayed_state
    delay = .2
    robot._sample()
    with pytest.raises(ConnectorUnavailable, match='stale connector feedback'):
        robot.read_state()
    assert not robot.recording_snapshot()['state_valid']

    delay = .04
    robot._sample()
    clock.now += .03
    for _ in range(2):
        assert robot.read_state()['feedback_age_s'] == pytest.approx({'left': .22, 'right': .08})
    clock.now += .04
    with pytest.raises(ConnectorUnavailable, match='stale connector feedback'):
        robot.read_state()


def image_reply(clock, number, cameras, errors):
    return {'lease_id': f'lease-{number}' if cameras else None,
            'images': {name: np.full((2, 3, 3), number, np.uint8) for name in cameras},
            'metadata': {name: {'timestamp': float(number), 'sequence': number,
                                'valid': True, 'received': clock.now} for name in cameras},
            'errors': errors}


@pytest.mark.parametrize('descriptor', [False, True])
def test_failed_camera_is_invalid_until_a_successful_refresh(proxy, descriptor):
    robot, clock = proxy
    released = []
    robot.client.release_images = lambda leases, **kw: released.extend(leases)
    cameras = tuple(robot.config['camera_topics'])
    reply = image_reply(clock, 1, cameras, {})
    robot.client.get_images = lambda *a, **kw: reply
    robot._sample()
    first = robot.read_images()['head'][0]
    assert not first.flags.writeable and first is not reply['images']['head']

    clock.now += .02
    error = {'head': 'head frame unavailable'}
    reply = image_reply(clock, 2, cameras if descriptor else ('left_wrist',), error)
    robot._sample()
    images, errors = robot.image_snapshot()
    assert errors == error and set(images) == {'left_wrist'}
    assert images['left_wrist'][1] == 2.
    preview = robot.camera_preview_snapshot()['head']
    assert not preview['valid'] and preview['error'] == error['head']
    if not descriptor:
        assert preview['image'] is first and preview['received'] == 100.
    assert not robot.recording_snapshot()['frames']['head']['valid']
    with pytest.raises(ImagesPending):
        robot.read_images()
    reply = image_reply(clock, 3, ('left_wrist',), error)
    robot._sample()
    with pytest.raises(ConnectorUnavailable, match='head frame unavailable'):
        robot.read_images()

    reply = image_reply(clock, 4, cameras, {})
    robot._sample()
    assert robot.read_images()['head'][1] == 4.
    assert robot.image_snapshot()[1] == {}
    assert released == ['lease-1', 'lease-2', 'lease-3', 'lease-4']


def test_missing_camera_without_prior_pixels_and_unreported_omission(proxy):
    robot, clock = proxy
    robot.client.get_images = lambda *a, **kw: image_reply(clock, 1, (), {'head': 'no decoded frame'})
    robot._sample()
    assert robot.image_snapshot() == ({}, {'head': 'no decoded frame', 'left_wrist': 'missing camera frame'})
    assert not robot.camera_preview_snapshot()


def test_low_rate_camera_can_repeat_only_within_original_receive_budget(proxy):
    robot, clock = proxy
    original = image_reply(clock, 1, tuple(robot.config['camera_topics']), {})
    robot.client.get_images = lambda *a, **kw: {**original, 'lease_id': f'lease-{clock.now}'}
    robot.client.release_images = lambda *a, **kw: None
    for elapsed in (0., .9):
        clock.now = 100. + elapsed
        robot._sample()
        assert robot.read_images()['head'][1] == 1.
    clock.now = 101.1
    robot._sample()
    with pytest.raises(ImagesPending, match='stale camera frame'):
        robot.read_images()
    clock.now += .01
    robot._sample()
    with pytest.raises(ConnectorUnavailable, match='stale camera frame'):
        robot.read_images()


@pytest.fixture
def snapshot_controller(monkeypatch):
    clock = SimpleNamespace(now=100.)
    monkeypatch.setattr(controller, 'time', SimpleNamespace(monotonic=lambda: clock.now))
    rc = object.__new__(RobotController)
    rc._performance = PerformanceLogger('INFO', 'test')
    rc._loop_trace = rc._observe_inflight = rc._operation = rc._inflight = None
    rc._state = 'running'
    rc._pool_wait = None
    rc._observation_serial = rc._request_serial = 0
    rc.buffer = ActionBuffer()
    rc._worker = SimpleNamespace(supports_observe=True)
    rc.robot = SimpleNamespace(generation=1, config={'camera_timeout_s': .25}, read_state=lambda: {},
        read_images=lambda: {name: (None, 1.) for name in CAMERAS})
    rc._pool = SimpleNamespace(acquire=lambda: pytest.fail('acquired a mixed snapshot'))
    return rc, clock


def test_snapshot_rejects_omitted_view_before_publishing(snapshot_controller):
    rc, _ = snapshot_controller
    rc.robot.read_images = lambda: {name: (None, 1.) for name in CAMERAS if name != 'head'}
    rc._pool.publish = lambda *args: pytest.fail('published an incomplete view')
    with pytest.raises(RuntimeError, match='head'):
        rc._snapshot()
    assert rc._observation_serial == 0


def test_single_busy_camera_skips_both_callbacks_and_times_out_in_current_generation(snapshot_controller):
    rc, clock = snapshot_controller
    attempts, notices = [], []
    rc._emit = lambda message, level: notices.append((message, level))

    def publish(camera, image, timestamp):
        if camera == 'head':
            attempts.append(camera)
            return False
        return True

    rc._pool.publish = publish
    rc._submit_prediction(rc._observe_tick())
    assert attempts == ['head']
    assert len(notices) == 1 and 'head' in notices[0][0] and notices[0][1] == 'warning'
    clock.now += .1
    rc._submit_prediction()
    assert len(notices) == 1
    for change_generation in (rc.buffer.invalidate, lambda: setattr(rc.robot, 'generation', 2)):
        clock.now += 1.
        change_generation()
        rc._submit_prediction()
    clock.now += .26
    with pytest.raises(RuntimeError, match='head') as failure:
        rc._observe_tick()
    assert not isinstance(failure.value, (ImagesPending, ConnectorUnavailable))
    assert rc._observation_serial == rc._request_serial == 0
    assert rc._observe_inflight is rc._inflight is None
