import tempfile
import time
from pathlib import Path

import pytest

from simulation_helpers import simulated_source, external, COMMON, SDK
from robot_control.connector import ConnectorRobot


def test_verifier_with_synthetic_device(tmp_path, monkeypatch):
    from verify_simulation import check_real

    monkeypatch.setenv("PYTHONPATH", f"{COMMON}:{SDK}")
    simulated_source(tmp_path, "mujoco", "managed")
    report = {}
    check_real(tmp_path / "mujoco", "managed", report)
    assert len(report["cameras"]) == 3 and report["submit_hz"] > 0
    assert len(report["receipts_ms"]) == 17 and report["hold_applied_hz"] > 0
    assert report["throughput"]["realtime_ratio"] > 0
    assert min(report["throughput"]["camera_hz"].values()) > 0


def test_external_handshake_requires_new_physics_and_all_new_images():
    from rc_sim.assets import selected
    from rc_sim.bridge import Bridge
    from rc_sim.driver import SimulationRobot
    from simulation_stub import Engine

    with tempfile.TemporaryDirectory(dir="/tmp") as d:
        root = Path(d)
        config = simulated_source(root, "mujoco", "external")
        source = root / "mujoco"
        folder, spec = selected(source)
        world = Bridge(Engine(folder, spec, 120), spec, source / ".cache/bridge.sock")
        world.start()
        try:
            world.tick()
            assert world.frames and world.history
            config["connect_timeout_s"] = 0.25
            # Still-fresh timestamps belong to the previous session.
            for _ in range(2):
                driver = SimulationRobot(config, source / "main.py")
                try:
                    with pytest.raises(TimeoutError, match="first frames"):
                        driver.connect()
                    assert driver.state is None and not any(driver.history.values())
                finally:
                    driver.close(deadline=time.monotonic() + 2)
        finally:
            world.close()


@pytest.mark.parametrize(
    "receipt",
    [
        {"applied": ["right", "right"]},
        {"applied": ["left"]},
        {"applied": ["left", "right", "extra"]},
        {"applied": ["left", "right"], "error": "failed"},
    ],
)
def test_ambiguous_simulation_receipts_never_succeed(monkeypatch, receipt):
    from rc_sim import driver

    robot = driver.SimulationRobot({"simulation": {"mode": "managed"}}, __file__)
    result = dict(id=1, session=robot.session, seq=1, timestamp_ns=10, monotonic_ns=20, **receipt)
    monkeypatch.setattr(driver, "send_message", lambda *args: None)
    monkeypatch.setattr(driver, "receive_message", lambda conn: result)
    with pytest.raises(RuntimeError, match="complete simulation application"):
        robot.execute_arms({"right": {}, "left": {}})


def test_external_check_never_attaches_to_normal_session(tmp_path):
    from verify_simulation import check_real

    simulated_source(tmp_path, "isaacsim", "external")
    with pytest.raises(RuntimeError, match="verification"):
        check_real(tmp_path / "isaacsim", "external", {})


def test_external_digest_mismatch_leaves_world_running():
    from rc_sim.driver import SimulationRobot
    from rc_sim.assets import selected, signature
    import json

    with tempfile.TemporaryDirectory(dir="/tmp") as d:
        root = Path(d)
        config = simulated_source(root, "mujoco", "external")
        source = root / "mujoco"
        worker = external(source)
        try:
            folder, _ = selected(source)
            manifest = json.loads((folder / "manifest.json").read_text())
            manifest["version"] = "wrong"
            digest = signature(manifest)
            (folder / "manifest.json").write_text(json.dumps(manifest))
            folder.rename(folder.parent / digest)
            (folder.parent / "ACTIVE").write_text(digest)
            driver = SimulationRobot(config, source / "main.py")
            with pytest.raises(RuntimeError, match="mismatch"):
                driver.connect()
            driver.close(deadline=time.monotonic() + 2)
            assert worker.poll() is None
        finally:
            worker.terminate()
            assert worker.wait(4) == 0


def test_managed_missing_engine_does_not_fall_back(tmp_path):
    from rc_sim.driver import SimulationRobot

    config = simulated_source(tmp_path, "mujoco", "managed")
    source = tmp_path / "mujoco"
    (source / "adapter.py").write_text('raise ImportError("no engine")')
    driver = SimulationRobot(config, source / "main.py")
    with pytest.raises(RuntimeError, match="simulation exited"):
        driver.connect()
    with pytest.raises(RuntimeError, match="exited"):
        driver.close(deadline=time.monotonic() + 2)
    assert driver.process.returncode != 0


@pytest.mark.parametrize("engine", ["mujoco", "isaacsim"])
@pytest.mark.parametrize("mode", ["managed", "external"])
def test_real_sdk_and_simulated_physics(engine, mode):
    with tempfile.TemporaryDirectory(dir="/tmp") as d:
        root = Path(d)
        simulated_source(root, engine, mode)
        config = dict(
            robot=dict(connector="body"),
            connector_directory=".",
            connectors={"body": dict(source=engine, config="device.yaml")},
        )
        worker = external(root / engine) if mode == "external" else None
        try:
            robot = ConnectorRobot(config, root)
            robot.connect()
            try:
                state = robot.read_state()
                assert len(state["qpos"]) == 14 and len(state["eef"]) == 14
                frames = robot.wait_images()
                assert set(frames) == {"head", "left_wrist", "right_wrist"}
                assert all(p.shape == (6, 10, 3) and not p.flags.writeable for p, _ in frames.values())
                assert robot.client.describe()["leases"] == 0
                left = dict(mode="qpos", values=[0.1, 1.45, 1.45, 0.0, 0.0, 0.0, -2.0])
                right = dict(mode="epos", values=state["eef"][7:])
                robot.execute_arms({"left": left, "right": dict(right, values=[10.0] * 7)})
                robot.execute_arms({"right": right, "left": left})
                results = []
                deadline = time.monotonic() + 4
                while len(results) < 2:
                    results.extend(robot.poll_results())
                    assert time.monotonic() < deadline
                    time.sleep(0.01)
                assert results[0]["arms"] == dict(left="not_published", right="not_published")
                assert results[0]["rejection"]["arm"] == "right" and not results[0]["events"]
                assert results[1]["success"] and len(results[1]["events"]) == 2
                assert robot.read_state()["qpos"][0] == pytest.approx(0.1)
            finally:
                robot.close()
            if worker:
                assert worker.poll() is None
                other = ConnectorRobot(config, root)
                other.connect()
                try:
                    assert other.read_state()["qpos"][0] == pytest.approx(0.1)
                    assert other.read_state()["simulation"]["session"] != state["simulation"]["session"]
                finally:
                    other.close()
        finally:
            if worker:
                worker.terminate()
                assert worker.wait(4) == 0
