"""Recording service lifetime and controller operations."""
import os
import signal
import threading
import time
from types import SimpleNamespace

import pytest
from controller_helpers import until
from robot_control.recording import RecordingService


def operation(controller, command):
    identity = controller.submit_control(command) if command in ("take", "return") else controller.submit(command)
    until(lambda: controller.get_operation(identity)['status'] in ('succeeded','failed','cancelled'), 8)
    result = controller.get_operation(identity)
    assert result['status']=='succeeded', result
    return result['result']


@pytest.fixture
def recorder(tmp_path):
    """Hold the external snapshot source so admission tests are deterministic."""
    created = []

    def create(**options):
        release, entered = threading.Event(), threading.Event()
        root = tmp_path / str(len(created))

        def snapshot():
            entered.set()
            release.wait(15)
            return dict(state={}, state_error=None, frames={})

        service = RecordingService(root, "faults", snapshot, **options)
        service.start()
        result = SimpleNamespace(service=service, root=root, process=service._process,
                                 release=release, entered=entered)
        created.append(result)
        return result

    yield create
    for item in created:
        item.release.set()
        if item.process.is_alive():
            os.kill(item.process.pid, signal.SIGCONT)
        item.service.shutdown(time.monotonic() + 2)
        if item.process.is_alive():
            item.process.kill()
            item.process.join(1)
        for connection in (item.service._sender, item.service._receiver):
            if connection and not connection.closed:
                connection.close()
        for thread in (item.service._sampler, item.service._feeder, item.service._manager):
            thread.join(.5)
