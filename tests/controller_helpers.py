"""Lightweight controller test doubles and their lifetime fixture."""
import copy
import json
import queue
import time

import numpy as np
import pytest


def until(predicate, timeout=3):
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("controller condition timed out")
        time.sleep(0.005)


class FakeProcess:
    instances = []
    order = []
    hang_start = False

    def __init__(self, directory, config, version=1, **kwargs):
        self.config = config
        self.config_version = version
        self.requests = []
        self.responses = queue.Queue()
        self.alive = False
        self.closed = False
        self.resets = 0
        self.kwargs = kwargs
        self.ready_event = kwargs.get('ready_event')
        self.instances.append(self)

    @property
    def runnable(self):
        return self.alive and not self.closed

    @property
    def has_readers(self):
        return not self.closed

    @property
    def cleanup_confirmed(self):
        return self.closed

    def start(self, cancel_event=None):
        self.alive = True
        self.order.append(("start", self.config["id"]))
        while self.hang_start:
            if cancel_event.is_set():
                raise RuntimeError("cancelled")
            time.sleep(0.005)

    def submit(self, request):
        self.requests.append(request)

    def finish(self, actions):
        request = self.requests[-1]
        self.responses.put({"type": "result", "images_released": True, **{key: request[key] for key in ["request_id", "generation", "config_version"]}, "actions": np.asarray(actions).tolist()})
        if self.ready_event is not None: self.ready_event.set()

    def poll(self):
        try:
            return self.responses.get_nowait()
        except queue.Empty:
            return None

    supports_configure = True

    def prepare_config(self, key, value, cancel=None):
        candidate = copy.deepcopy(self.config)
        node = candidate
        parts = key.split('.')
        for part in parts[:-1]:
            node = node[part]
        if parts[-1] not in node:
            raise ValueError("unknown configuration field")
        node[parts[-1]] = json.loads(value)
        return {"config": candidate, "action": "reset" if key == "execution.call_every_actions" else None}

    def apply_config(self, config, next_version, action, cancel=None):
        if action == "reset":
            self.reset_context(cancel_event=cancel)
        self._prepared_config = (copy.deepcopy(config), next_version)

    def commit_config(self, config, version, cancel=None):
        assert self._prepared_config == (config, version)

    def publish_config(self, config, version):
        self.config.clear()
        self.config.update(copy.deepcopy(config))
        self.config_version = version

    def abort_config(self, cancel=None):
        self._prepared_config = None

    def update_config(self, patch, version, cancel_event=None):
        self.config_version = version

    def reset_context(self, cancel_event=None):
        self.resets += 1

    def close(self, *, deadline=None):
        if not self.closed:
            self.order.append(("close", self.config["id"]))
        self.closed = True
        self.alive = False
        return False


@pytest.fixture
def setup_controller(tmp_path):
    from config_helpers import connector_config
    from connector_helpers import MockRobot
    from robot_control.controller import RobotController
    FakeProcess.instances = []
    FakeProcess.order = []
    FakeProcess.hang_start = False
    for identity in ["first", "second"]:
        directory = tmp_path / "policy" / identity
        directory.mkdir(parents=True)
        (directory / "main.py").write_text("\n".join(f"def {name}(*args): pass" for name in ["initialize", "policy", "reset_context", "release"]))
        (directory / "main.py").with_name("compose.yaml").write_text("services:\n  policy:\n    image: fixture:local\n")
        (directory / "policy.yaml").write_text(json.dumps({"schema_version": 3, "id": identity,  "execution": {"mode": "sync", "call_every_actions": 2, "control_mode": "qpos"}, "params": {"value": 1}, "hot_reloadable": ["params.value", "execution.mode"]}))
    config = {"schema_version": 3, "frequency_hz": 100, "policy_directory": "policy", "startup_policy": "first", "robot": {"connector": "body"}, "safety": {"enabled": False, "reference_frequency_hz": 50, "max_delta_per_step": [0.1]*14}, "reset_qpos": [0]*14, "outputs_directory": "outputs", "timeouts": {"initialize_s": 2, "inference_s": 2, "release_s": 1}}
    path = tmp_path / "rc.yaml"
    path.write_text(json.dumps(connector_config(config)))
    robot = MockRobot()
    controller = RobotController(path, robot=robot, process_factory=FakeProcess)
    yield controller, robot, tmp_path
    controller.submit("exit")
    assert controller.done.wait(3)
    assert robot.closed
    FakeProcess.hang_start = False


def ready(controller):
    controller.start()
    try:
        until(lambda: controller.status()["policy"] == "first" and controller.status()["state"] == "paused")
    except AssertionError as exc:
        raise AssertionError(f"{controller.status()} {controller.read_events()}") from exc
    return FakeProcess.instances[-1]


def call(controller, line):
    identity = controller.submit_control(line) if line in ("take", "return") else controller.submit(line, origin="mcp")
    return controller.wait_operation(identity, 2)


def finish(worker, *, pause=True, modes=None, request=None, actions=None, **extra):
    request = request or worker.requests[-1]
    response = {'type': 'result', 'images_released': True, **{key: request[key] for key in ('request_id', 'generation', 'config_version')},
                'actions': actions if actions is not None else [[.8] * 14] * 8, **extra}
    if pause:
        response['control_requests'] = [{'type': 'pause', 'reason': 'task complete'}]
    if modes is not None:
        response['modes'] = modes
    worker.responses.put(response)


def report(worker, *, outcome='completed', message='任务结果', request=None, **extra):
    finish(worker, pause=False, request=request, control_requests=[
        {'type': 'finish', 'outcome': outcome, 'message': message}], **extra)
