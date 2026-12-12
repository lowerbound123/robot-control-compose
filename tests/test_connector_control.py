import threading

import numpy as np
from connector_control_helpers import delayed_robot, receipt
from controller_helpers import ready, until


def test_rc_submits_before_ack_and_consumes_only_after_publication(setup_controller, monkeypatch):
    controller, robot, _ = setup_controller
    submitted, receipts = delayed_robot(monkeypatch, robot)
    worker = ready(controller)
    controller.registry.get('first').config['execution'].update(mode='async', call_every_actions=100)
    controller.submit('resume')
    until(lambda: worker.requests)
    worker.finish(np.array([[i / 100.] * 14 for i in range(12)]))
    until(lambda: len([row for row in submitted if row[1][6] >= 0]) >= 3)
    targets = [row for row in submitted if row[1][6] >= 0]
    assert controller.buffer.consumed == 0
    np.testing.assert_allclose([v[1][0] for v in targets[:3]], [0, .01, .02])
    assert all(row[2] == 'rc-control' for row in submitted)
    for identity, _, _ in submitted:
        if identity <= targets[0][0]: receipts.append(receipt(identity))
    until(lambda: controller.buffer.consumed == 1)
    controller.wait_operation(controller.submit_control('take'), 2)
    for identity, _, _ in submitted:
        if identity > targets[0][0]: receipts.append(receipt(identity))
    until(lambda: not receipts)
    assert controller.buffer.consumed == 1
    assert controller.control_owner == 'mcp'


def test_partial_failure_never_consumes_and_stops_new_submissions(setup_controller, monkeypatch):
    controller, robot, _ = setup_controller
    submitted, receipts = delayed_robot(monkeypatch, robot)
    worker = ready(controller)
    controller.registry.get('first').config['execution'].update(mode='async', call_every_actions=100)
    controller.submit('resume')
    until(lambda: worker.requests)
    worker.finish(np.ones((12, 14)))
    # Ignore idle holds. A success following a partial failure in the same
    # receipt batch must not consume either target or restart submissions.
    until(lambda: sum(values[6] >= 0 for _, values, _ in submitted) >= 2)
    with controller._lock:
        robot.config['reconnect_attempts'] = 0
        count = len(submitted)
        first = next(i for i, values, _ in submitted if values[6] >= 0)
        receipts.extend(receipt(i, i != first) for i, _, _ in submitted)
    until(lambda: controller.connector_status()['retry_available'])
    assert not receipts and controller.status()['state'] == 'connector_fault'
    assert len(submitted) == count and controller.buffer.consumed == 0


def test_available_target_is_submitted_before_observation_copy(setup_controller, monkeypatch):
    controller, robot, _ = setup_controller
    ready(controller)
    order = []
    with controller._lock:
        controller.registry.get('first').config['execution'].update(mode='async', call_every_actions=100)
        controller._state = 'running'
        controller._needs_request = False
        controller.buffer.install(np.ones((10, 14)))
        monkeypatch.setattr(controller, '_observe_tick', lambda: order.append('observe'))
        monkeypatch.setattr(robot, 'execute', lambda values: order.append('send'))
        controller._tick()
        assert order[:2] == ['send', 'observe']


def test_paused_controller_still_collects_observation_release(setup_controller):
    from types import SimpleNamespace
    controller, _, _ = setup_controller
    ready(controller)
    released = []
    observer = type('Observer', (), {'poll_observation': lambda self: {'type': 'observation_result', 'images_released': True}})()
    lease = SimpleNamespace(release=lambda: released.append(True))
    with controller._lock:
        controller._observe_inflight = (observer, lease, controller.buffer.generation)
        controller._tick()
        assert released == [True]
        assert controller._observe_inflight is None


def test_exit_stops_new_hold_submissions_while_policy_release_is_pending(setup_controller):
    import time
    controller, robot, _ = setup_controller
    worker = ready(controller)
    entered, finish = threading.Event(), threading.Event()
    original = worker.close
    def close(*, deadline=None):
        entered.set()
        assert finish.wait(2)
        return original()
    worker.close = close
    try:
        controller.submit('exit')
        assert entered.wait(1)
        count = len(robot.commands)
        time.sleep(.06)
        assert len(robot.commands) == count
    finally: finish.set()


def test_sync_waits_for_target_receipt_before_starting_next(setup_controller, monkeypatch):
    controller, robot, _ = setup_controller
    submitted, receipts = delayed_robot(monkeypatch, robot)
    worker = ready(controller)
    with controller._lock:
        controller.registry.get('first').config['execution'].update(mode='sync', call_every_actions=1)
        controller._state = 'running'
        controller._needs_request = False
        controller.buffer.install(np.ones((2, 14)))
        monkeypatch.setattr(controller, '_observe_tick', lambda: None)
        before = len(submitted)
        controller._tick()
        assert len(submitted) == before + 1
        target_id = submitted[-1][0]
        for _ in range(4): controller._tick()
        assert len(submitted) == before + 5
        np.testing.assert_allclose([row[1] for row in submitted[before:]], np.ones((5,14)))
        assert not worker.requests and controller.buffer.consumed == 0
        receipts.append(receipt(target_id))
        controller._collect_publications()
        controller._tick()
        assert controller.buffer.consumed == 1
        assert len(worker.requests) == 1 and len(submitted) == before + 6


def test_sync_retry_finishes_protected_tail_instead_of_request_loop(setup_controller, monkeypatch):
    controller, robot, _ = setup_controller
    submitted, receipts = delayed_robot(monkeypatch, robot)
    worker = ready(controller)
    with controller._lock:
        controller.registry.get('first').config['execution'].update(mode='sync', call_every_actions=1)
        controller._state = 'running'
        controller.buffer.install(np.ones((2, 14)))
        first = controller.buffer.reserve()
        controller.buffer.pin_current()
        controller.buffer.confirm(first)
        request = controller.buffer.begin_request()
        assert not controller.buffer.accept(request, controller.buffer.remaining())
        assert controller.buffer.last_trim == 1
        controller._needs_request = True
        monkeypatch.setattr(controller, '_observe_tick', lambda: None)
        before = len(submitted)
        controller._tick()
        assert len(submitted) == before + 1
        assert not worker.requests
        receipts.append(receipt(submitted[-1][0]))
        controller._collect_publications()
        assert controller.buffer.consumed == 2 and not len(controller.buffer.remaining())
        controller._tick()
        assert len(worker.requests) == 1
