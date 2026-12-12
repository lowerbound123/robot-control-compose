"""Worker replies, command results and bounded waits."""
import time

import pytest


def wait_response(worker):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        result = worker.poll()
        if result:
            return result
        time.sleep(.01)
    pytest.fail("worker produced no response")


SOURCE = """
import time
from pathlib import Path
from rc_policy_sdk import BasePolicy, PolicyCapabilities
class Policy(BasePolicy):
    capabilities = PolicyCapabilities(monitor=True)
    def initialize(self, config, *, services):
        super().initialize(config, services=services)
        self.root, self.calls = Path(config['params']['root']), 0
    def step(self, state, action_chunk, images, *, call):
        (self.root / 'infer').touch()
        time.sleep(.4)
        return self.make_result([[0] * 14])
    def monitor(self):
        root = self.root
        self.calls += 1
        (root / 'reading').touch()
        while (root / 'hang').exists(): time.sleep(.01)
        (root / 'reading').unlink()
        if (root / 'invalid').exists(): return {'bad': True}
        return {'count': self.calls, 'text': '中文', 'version': self.policy_config['params'].get('value', 0)}
    def reset(self):
        assert not (self.root / 'reading').exists()
        self.calls = 0
    def close(self):
        if hasattr(self, 'root'):
            assert not (self.root / 'reading').exists()
            (self.root / 'released').touch()
"""


def wait_until(callback, timeout=3, *, interval=.005, message="condition did not complete"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = callback()
        if result:
            return result
        time.sleep(interval)
    raise AssertionError(message)


def command_result(worker):
    result = command_reply(worker)
    assert result["type"] == "command_result", result
    return result


def command_reply(worker):
    def completed():
        message = worker.poll_command()
        return message if message and message["type"] != "command_started" else None
    return wait_until(completed, 5)


def completion_ready(predicate, timeout=2):
    return wait_until(predicate, timeout, message='completion condition timed out')


def wait(predicate, timeout=15):
    return wait_until(predicate, timeout, interval=.01, message='worker integration condition timed out')
