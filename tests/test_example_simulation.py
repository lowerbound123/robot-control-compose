"""Local worker integration with the real SDK and synthetic ACOne physics."""

import json
import pytest

from controller_helpers import until
from example_helpers import command
from project_templates import copy_templates
from simulation_helpers import ROOT, simulated_source


@pytest.mark.parametrize("chain", [False, True])
@pytest.mark.parametrize("example_rc", [("mixed", "sync")], indirect=True)
def test_example_reject_and_resume_with_simulator(example_rc, chain):
    rc = example_rc
    if chain:
        copy_templates(ROOT / "policy/example_chain", rc.registry.directory / "example_chain")
        command(rc, "policy switch example_chain")
    before = rc._worker
    root = rc.root / "test-connectors"
    settings = simulated_source(root, "mujoco", "managed")
    settings["reset_qpos"] = [4.5] + [0] * 13
    settings["safety"] = {"enabled": False}
    (root / "mujoco/device.yaml").write_text(json.dumps(settings))
    folder = rc.connector_profiles.directory
    folder.mkdir(exist_ok=True)
    (folder / "simulation.yaml").write_text(
        json.dumps(dict(connector="body", source="mujoco", config="device.yaml"))
    )
    rc._initial_robot_config["connector_directory"] = str(root)
    command(rc, "connector switch simulation")
    assert rc._worker is before and rc.status()["state"] == "paused"
    process = rc.robot.raw.process
    generation = rc.robot.generation
    command(rc, "reset", status="failed")
    until(
        lambda: (
            rc.connector_status()["last_rejection"] is not None
            and not rc.connector_status()["rejection_draining"]
        ),
        5,
    )
    assert rc.status()["state"] == "paused" and rc.robot.generation == generation
    assert rc.robot.raw.process is process and process.poll() is None
    assert rc.connector_status()["last_rejection"]["code"] == "joint_limit"
    command(rc, "resume")
    until(lambda: rc.status()["consumed"] >= 3, 6)
    command(rc, "pause")
    assert rc._worker is before and rc.robot.raw.client.describe()["target_rejection_v1"]
