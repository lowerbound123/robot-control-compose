import queue
import threading
import time

import pytest

from robot_control.lifecycle_types import ControlFence, DeploymentRequest, PrepareGroup
from robot_control.lifecycle_service import StagePort
from test_controller import setup_controller


def test_stage_uses_only_approved_generation():
    events = queue.Queue()
    source = ControlFence('run', 2, 3)
    prepared = ControlFence('run', 2, 4)
    request = DeploymentRequest(7, None, 'tui', 'switch', source, time.monotonic() + 1, ())
    port = StagePort(events, threading.Event())
    accepted = []

    def receive():
        first = events.get(timeout=1)
        accepted.append(first.expected)
        first.accept(prepared)
        second = events.get(timeout=1)
        accepted.append(second.expected)
        second.reject('control changed')

    thread = threading.Thread(target=receive)
    thread.start()
    fence = port.exchange(request, source, PrepareGroup(), threading.Event())
    with pytest.raises(RuntimeError, match='control changed'):
        port.exchange(request, fence, PrepareGroup(), threading.Event())
    thread.join(1)
    assert accepted == [source, prepared]


def test_expired_stage_cannot_commit():
    events = queue.Queue()
    source = ControlFence('run', 2, 3)
    request = DeploymentRequest(8, 'op', 'mcp', 'switch', source, time.monotonic() + .02, ())
    port = StagePort(events, threading.Event())
    with pytest.raises(TimeoutError):
        port.exchange(request, source, PrepareGroup(), threading.Event())
    assert not events.get_nowait().claim()


def test_late_ready_retires_candidate_after_generation_changes(setup_controller, monkeypatch):
    from test_controller import FakeProcess, ready, until
    controller, _, _ = setup_controller
    ready(controller)
    original = FakeProcess.start
    started, finish = threading.Event(), threading.Event()

    def delayed(worker, cancel_event=None):
        original(worker, cancel_event)
        started.set()
        assert finish.wait(2)

    monkeypatch.setattr(FakeProcess, 'start', delayed)
    operation = controller.submit('policy switch second')
    assert started.wait(2)
    with controller._lock:
        controller._pause()
    finish.set()
    until(lambda: controller.get_operation(operation)['status'] in ('cancelled', 'failed'))
    assert controller.status()['policy'] is None
    assert FakeProcess.instances[-1].closed
