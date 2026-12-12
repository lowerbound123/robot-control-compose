import json
import threading
import time

import pytest

import prepare_simulation
from rc_sim.assets import selected
from robot_control.connector import ConnectorRobot
from runtime_helpers import manager
from simulation_helpers import ROOT, geometry, module, simulated_source


def test_offline_model_and_wrong_archive(tmp_path):
    pack = tmp_path / "bad.7z"
    pack.write_bytes(b"broken")
    with pytest.raises(ValueError, match="SHA-256"):
        prepare_simulation.acquire(pack)
    spec = geometry(tmp_path)
    xml = module("mujoco").build_xml(tmp_path, spec)
    assert len(xml.findall(".//joint")) == len(xml.findall("actuator/position")) == 16
    assert set(c.get("name") for c in xml.findall(".//camera")) == set(spec["cameras"])
    (tmp_path / "meshes/left_link2.STL").unlink()
    with pytest.raises(ValueError, match="geometry"):
        module("mujoco").build_xml(tmp_path, spec)


@pytest.mark.parametrize("source", ["mujoco", "isaacsim"])
def test_no_arbitrary_manifest_or_mount(tmp_path, source):
    root = tmp_path / "connector"
    simulated_source(root, source, "managed")
    directory = root / source
    (directory / "compose.yaml").write_text(json.dumps({"services": {"connector": {"image": "stub"}}}))
    runtime, _ = manager(tmp_path)
    runtime.context["connector_rpc_volume"] = "connector-rpc"
    config = dict(
        robot=dict(connector="body"),
        connector_directory="connector",
        connectors=dict(body=dict(source=source, config="device.yaml")),
    )
    robot = ConnectorRobot(config, tmp_path)
    robot.runtime = runtime
    robot.prepare(threading.Event(), deadline=time.monotonic() + 5)
    model = json.loads(robot._prepared_spec.model_json)["services"]["connector"]
    assert ("gpus" in model) == (source == "isaacsim")
    assert any(m["target"].endswith("simulation-common/src") and m["read_only"] for m in model["volumes"])
    assert model["ipc"].startswith("container:")
    folder, spec = selected(directory)
    (folder / spec["scene"]).write_text("changed")
    with pytest.raises(ValueError, match="integrity"):
        selected(directory)
    with pytest.raises(ValueError, match="integrity"):
        ConnectorRobot(config, tmp_path).prepare()
    (directory / ".cache/ACTIVE").write_text("../unsafe")
    with pytest.raises(ValueError):
        ConnectorRobot(config, tmp_path).prepare()


@pytest.mark.parametrize("source", ["mujoco", "isaacsim"])
def test_source_templates_and_opt_in(source, tmp_path, monkeypatch):
    from robot_control.yaml_config import load_yaml_config
    from robot_control.connector_profiles import validate_robot
    import setup_project

    for mode in ["managed", "external"]:
        profile = source + "-acone" + ("-external" if mode == "external" else "")
        spec = load_yaml_config(ROOT / "configs/robots" / (profile + ".yaml.example"))
        validate_robot(spec)
        template = ROOT / "connector" / spec["source"] / (spec["config"] + ".example")
        device = load_yaml_config(template)
        assert spec["source"] == source and device["simulation"]["mode"] == mode
        assert len(device["reset_qpos"]) == 14
    seen = []
    monkeypatch.setattr(setup_project, "run_command", lambda command, root: seen.append(command))
    setup_project.prepare_images(ROOT, [], {"uid": 1000, "gid": 1000}, [source], build_base=False)
    assert len(seen) == 1 and seen[0][-2:] == ["build", "connector"]
    assert str(ROOT / "connector" / source / "compose.yaml") in seen[0]


def test_bad_conversion_does_not_replace_active(tmp_path, monkeypatch):
    source = tmp_path / "connector/mujoco"
    simulated_source(tmp_path / "connector", "mujoco", "managed")
    (source / "Dockerfile").touch()
    (source / "requirements.lock").touch()
    prior = (source / ".cache/ACTIVE").read_text()
    monkeypatch.setattr(prepare_simulation, "ROOT", tmp_path)
    monkeypatch.setattr(prepare_simulation, "acquire", lambda _: None)
    monkeypatch.setattr(prepare_simulation, "extract", lambda archive, work: geometry(work))

    def fail(*args):
        raise RuntimeError("conversion failed")

    monkeypatch.setattr(prepare_simulation, "convert", fail)
    with pytest.raises(RuntimeError, match="conversion failed"):
        prepare_simulation.prepare("mujoco", force=True)
    assert selected(source)[1]["digest"] == prior


def test_managed_isaac_requires_explicit_consent_before_launch(tmp_path):
    from robot_control.connector import prepare_simulation

    cfg = simulated_source(tmp_path, "isaacsim", "managed")
    cfg["simulation"]["accept_eula"] = False
    with pytest.raises(ValueError, match="EULA"):
        prepare_simulation(tmp_path / "isaacsim", cfg)


def test_no_gpu_for_external_client(tmp_path):
    import socket
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory(dir="/tmp") as directory:
        root = Path(directory)
        simulated_source(root / "connector", "isaacsim", "external")
        source = root / "connector/isaacsim"
        (source / "compose.yaml").write_text(json.dumps({"services": {"connector": {"image": "stub"}}}))
        runtime, _ = manager(tmp_path)
        runtime.context["connector_rpc_volume"] = "connector-rpc"
        config = dict(
            robot=dict(connector="body"),
            connector_directory="connector",
            connectors=dict(body=dict(source="isaacsim", config="device.yaml")),
        )
        robot = ConnectorRobot(config, root)
        robot.runtime = runtime
        with pytest.raises(ValueError, match="external"):
            robot.prepare()
        with socket.socket(socket.AF_UNIX) as sock:
            sock.bind(str(source / ".cache/bridge.sock"))
            robot.prepare()
            model = json.loads(robot._prepared_spec.model_json)["services"]["connector"]
            assert "gpus" not in model and "ACCEPT_EULA" not in model["environment"]
