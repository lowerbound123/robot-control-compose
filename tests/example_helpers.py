"""Isolated mock deployment and command helpers for the shipped example."""
import json
from pathlib import Path

import pytest

from config_helpers import read_config, connector_config
from controller_helpers import until
from project_templates import copy_templates


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def example_rc(tmp_path, monkeypatch, request):
    from host_helpers import LocalPolicyProcess
    from robot_control.controller import RobotController

    folder = copy_templates(ROOT / "policy/example", tmp_path / "policy/example")
    mode, scheduling = getattr(request, "param", ("qpos", "sync"))
    manifest = read_config(folder / "policy.yaml")
    manifest["execution"].update(control_mode=mode, mode=scheduling, call_every_actions=3)
    manifest["params"]["chunk_size"] = 4
    (folder / "policy.yaml").write_text(json.dumps(manifest))
    config = read_config(ROOT / "configs/rc.mock.yaml.example")
    config.update(policy_directory="policy", startup_policy="example", outputs_directory="outputs",
                  timeouts=dict(initialize_s=10, inference_s=5, release_s=3))
    device = tmp_path / 'mock-device.yaml'
    device.write_text(json.dumps(dict(initial_qpos=[.01] * 14, initial_epos=[.02] * 14, image_size=[12, 16])))
    connector_config(config, device=device)
    (tmp_path / "rc.yaml").write_text(json.dumps(config))
    monkeypatch.chdir(tmp_path)  # snapshot and every other file belong to this deployment.
    rc = RobotController(tmp_path / "rc.yaml", process_factory=LocalPolicyProcess)
    rc.start()
    try:
        until(lambda: rc.status()["policy"] == "example" and rc.status()["state"] == "paused", 10)
        yield rc
    finally:
        rc.submit("exit")
        assert rc.done.wait(15), rc.status()
        assert rc.exit_code == 0 and rc.robot.closed and rc._pool._bytes == 0, rc.read_events()


def command(rc, line, *, status="succeeded"):
    identity = rc.submit_control(line) if line in ("take", "return") else rc.submit(line)
    reply = rc.wait_operation(identity, 12)
    assert reply["status"] == status, json.dumps(reply, ensure_ascii=False)
    return reply.get("result")


@pytest.fixture
def example_mcp(example_rc):
    from robot_control.mcp_server import MCPService
    service = MCPService(example_rc, {"port": 0}, allow_ephemeral=True)
    service.start()
    try:
        yield service
    finally:
        service.close()
