"""Test policy implementing the command protocol and its controller fixture."""
import json
import sys
import time

import pytest
from config_helpers import connector_config
from controller_helpers import until

SOURCE = '''
import json
import threading
import time
from pathlib import Path

from rc_policy_sdk import BasePolicy, PolicyCapabilities

class Policy(BasePolicy):
    capabilities = PolicyCapabilities(configure=True)
    def configure(self, candidate, key, value, callback):
        parts = key.split('.')
        node = candidate
        for part in parts[:-1]: node = node[part]
        if parts[-1] not in node: raise ValueError("unknown config field")
        node[parts[-1]] = json.loads(value)

    def initialize(self, config, *, services):
        super().initialize(config, services=services)
        self.barrier = threading.Barrier(3)
        self.root = Path(config["params"]["root"])
    def step(self, state, action_chunk, images, *, call):
        self.barrier.wait(3)
        return self.make_result([[0] * 14])
    def meet(self, value):
        self.barrier.wait(3)
        return value

    def delay(self, label, seconds):
        (self.root / (label + ".start")).touch()
        time.sleep(seconds)
        (self.root / (label + ".end")).touch()
        return label

    def ping(self): return "pong"
    def duplicate(self): return {1: "integer", "1": "string"}
    def huge_error(self): raise ValueError("x" * (4 * 1024 * 1024 + 100))
    def surrogate_error(self): raise ValueError(chr(0xd800))
    def broken_error(self):
        class Broken(Exception):
            def __str__(self): raise RuntimeError("broken __str__")
        raise Broken()
    def die(self):
        import os
        os._exit(17)
    def bad(self): raise ValueError("intentional failure")
    def invalid(self): return float("nan")
    def reset(self):
        assert not (self.root / "active.start").exists() or (self.root / "active.end").exists()
        (self.root / "reset").touch()
    def close(self):
        if hasattr(self, "root"): (self.root / "release").touch()
'''


def worker_config(root, workers=4):
    return {"id": "commands",  "params": {"root": str(root)},
            "execution": {"control_mode": "qpos", "tui_command_workers": workers},
            "tui_commands": {
                "meet": {"handler": "meet", "args": ["str"]},
                "delay": {"handler": "delay", "args": ["str", "float"], "timeout_s": .15},
                "unlimited": {"handler": "delay", "args": ["str", "float"]},
                "bad": {"handler": "bad", "args": []},
                "die": {"handler": "die", "args": []},
                "direct": {"handler": "ping", "args": []},
                "duplicate": {"handler": "duplicate", "args": []},
                "huge_error": {"handler": "huge_error", "args": []},
                "surrogate_error": {"handler": "surrogate_error", "args": []},
                "broken_error": {"handler": "broken_error", "args": []},
                "invalid": {"handler": "invalid", "args": []}}}


def wait_commands(worker, count, timeout=4):
    results = {}
    deadline = time.monotonic() + timeout
    while len(results) < count and time.monotonic() < deadline:
        message = worker.poll_command()
        if message and message["type"] != "command_started":
            results[message["command_id"]] = message
        time.sleep(.005)
    assert len(results) == count, results
    return results


@pytest.fixture
def command_controller(tmp_path, monkeypatch, request):
    from connector_helpers import MockRobot
    from host_helpers import LocalPolicyProcess as PolicyProcess
    from robot_control.controller import RobotController

    for name in ("first", "second"):
        directory = tmp_path / "policy" / name
        directory.mkdir(parents=True)
        (directory / "main.py").write_text(getattr(request, "param", SOURCE))
        (directory / "main.py").with_name("compose.yaml").write_text("services:\n  policy:\n    image: fixture:local\n")
        config = worker_config(directory, workers=2)
        config.update(schema_version=3, id=name, hot_reloadable=["params.value"])
        config["params"]["value"] = 1
        config["execution"].update(mode="sync", call_every_actions=1)
        (directory / "policy.yaml").write_text(json.dumps(config))
    config = {"schema_version": 3, "frequency_hz": 100, "policy_directory": "policy",
              "startup_policy": "first", "robot": {"connector": "body"},
              "safety": {"enabled": False, "reference_frequency_hz": 50, "max_delta_per_step": [.1]*14},
              "reset_qpos": [0]*14, "outputs_directory": "outputs",
              # These tests exercise commands, not cold Python/NumPy startup
              # deadlines; allow container CPU scheduling during suite setup.
              "timeouts": {"initialize_s": 10, "inference_s": 3, "release_s": .2}}
    path = tmp_path / "rc.yaml"
    path.write_text(json.dumps(connector_config(config)))
    def factory(*args, **kwargs):
        return PolicyProcess(*args, python_command=[sys.executable], **kwargs)
    controller = RobotController(path, robot=MockRobot(), process_factory=factory)
    controller.start()
    try:
        try:
            until(lambda: controller.status()["policy"] == "first" and controller.status()["state"] == "paused", 15)
        except AssertionError as exc:
            raise AssertionError(f"{controller.status()} {controller.read_events()}") from exc
        yield controller, tmp_path
    finally:
        controller.submit("exit")
        assert controller.done.wait(10)


def completed(controller, identity, timeout=5):
    until(lambda: controller.get_operation(identity)["status"] in ("succeeded", "failed", "cancelled"), timeout)
    return controller.get_operation(identity)
