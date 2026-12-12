from types import SimpleNamespace

import mujoco_native
import numpy as np
import pytest
from rc_sim.model import CAMERAS
from simulation_helpers import geometry, module


def test_named_actuators_never_teleport_or_move_unselected_arm():
    adapter = module("mujoco")
    engine = adapter.Engine.__new__(adapter.Engine)
    engine.data = SimpleNamespace(
        ctrl=np.zeros(16), qpos=np.arange(23.0), qvel=np.zeros(22), qfrc_actuator=np.arange(22.0)
    )
    engine.pos = list(range(7, 23))
    engine.vel = list(range(6, 22))
    engine.ctrl = list(reversed(range(16)))
    before = engine.sample()[0]
    engine.apply({"left": np.arange(8.0)})
    assert np.array_equal(engine.data.ctrl[:8], np.zeros(8))
    assert np.array_equal(engine.data.ctrl[8:], np.arange(8.0)[::-1])
    assert np.array_equal(before, engine.sample()[0])
    assert engine.sample()[2][0] == 6


def test_render_gate_and_context_release():
    adapter = module("mujoco")
    engine = adapter.Engine.__new__(adapter.Engine)
    calls = []
    engine.api = SimpleNamespace(
        mj_step=lambda m, d: calls.append("physics"), mj_forward=lambda m, d: calls.append("forward")
    )
    engine.model = engine.data = engine.viewer = None
    engine.cameras = CAMERAS
    engine.owns_renderer = True
    engine.renderer = SimpleNamespace(
        update_scene=lambda d, camera: calls.append(camera),
        render=lambda: np.zeros((2, 2, 3), np.uint8),
        close=lambda: calls.append("close"),
    )
    assert not engine.step(False)
    assert set(engine.step(True)) == set(CAMERAS)
    engine.close()
    assert calls == ["physics", "forward", "physics", "forward", *CAMERAS, "close"]


def test_launcher_isolates_mac_and_ubuntu_backends():
    stale = {
        "MUJOCO_GL": "osmesa",
        "PYOPENGL_PLATFORM": "osmesa",
        "RC_SIM_PYTHON": "/other",
        "PYTHONHOME": "/old",
    }
    mac = mujoco_native.environment("darwin", True, stale)
    assert mac["MUJOCO_GL"] == "cgl" and not {"PYOPENGL_PLATFORM", "RC_SIM_PYTHON", "PYTHONHOME"} & mac.keys()
    assert stale["RC_SIM_PYTHON"] == "/other"
    for system, gui, binary in [
        ("darwin", True, "mjpython"),
        ("darwin", False, "python"),
        ("linux", True, "python"),
        ("linux", False, "python"),
    ]:
        options = mujoco_native.parse_args(["serve", "--gui"] if gui else ["serve"])
        cmd = mujoco_native.command(options, system)
        assert cmd[0].name == binary and cmd[1].name == "runner.py"
    for backend in ("egl", "osmesa"):
        env = mujoco_native.environment("linux", False, {"MUJOCO_GL": backend})
        assert env["MUJOCO_GL"] == env["PYOPENGL_PLATFORM"] == backend
    assert mujoco_native.environment("linux", False, {})["MUJOCO_GL"] == "osmesa"
    gui = mujoco_native.environment("linux", True, stale)
    assert gui["MUJOCO_GL"] == "glfw" and "PYOPENGL_PLATFORM" not in gui


def test_ubuntu_docker_verifier_stays_independent_from_native(tmp_path):
    from verify_simulation import docker_command

    command = docker_command("mujoco", "managed", tmp_path)
    assert command[:3] == ["docker", "run", "--rm"]
    assert "robot-control-compose-mujoco-connector:local" in command
    assert "--native" not in command and "--gpus" not in command and "--inside" in command


def test_fast_render_is_opt_in_and_preserves_camera_geometry(tmp_path):
    from xml.etree import ElementTree as ET

    import prepare_simulation

    spec = geometry(tmp_path)
    adapter = module("mujoco")
    normal = adapter.build_xml(tmp_path, spec)
    fast = adapter.build_xml(tmp_path, dict(spec, mujoco_render="fast"))
    assert normal.find("visual/quality") is None and "castshadow" not in normal.find("worldbody/light").attrib
    assert fast.find("visual/quality").get("offsamples") == "0"
    assert fast.find("worldbody/light").get("castshadow") == "false"
    fast.find("visual").remove(fast.find("visual/quality"))
    del fast.find("worldbody/light").attrib["castshadow"]
    assert ET.tostring(normal) == ET.tostring(fast)
    with pytest.raises(ValueError, match="only to MuJoCo"):
        prepare_simulation.prepare("isaacsim", fast_render=True)
    options = mujoco_native.parse_args(["prepare", "--fast-render", "--archive", "archive.7z"])
    cmd = mujoco_native.command(options, "linux")
    assert "--fast-render" in cmd and "--native" in cmd and "mujoco" in cmd


@pytest.mark.parametrize("render_cost", [0.010, 0.040, 0.060, 0.100])
def test_late_render_skips_camera_slots_but_not_physics_or_commands(tmp_path, monkeypatch, render_cost):
    import queue

    from rc_connector_sdk.actions import arm_targets
    from rc_sim import bridge
    from simulation_stub import Engine

    spec = dict(geometry(tmp_path), engine="mujoco", digest="test")
    engine = Engine(tmp_path, spec, 240)
    world = bridge.Bridge(engine, spec, tmp_path / "unused", physics_hz=240, camera_hz=30)
    clock = 10.0
    renders = []
    stopped = []
    real_step = engine.step

    def advance(delay):
        nonlocal clock
        clock += delay

    def step(render):
        renders.append(render)
        advance(render_cost if render else 0.0001)
        return real_step(render)

    monkeypatch.setattr(
        bridge,
        "time",
        SimpleNamespace(
            monotonic=lambda: clock, time=lambda: clock, time_ns=lambda: 0, monotonic_ns=lambda: 0
        ),
    )
    engine.step = step
    engine.is_running = lambda: len(renders) < 240
    world.start = lambda: None
    world.close = lambda: stopped.append(True)
    world.stop.wait = advance
    reply = queue.Queue()
    world.commands.put_nowait((arm_targets(spec["initial"]), reply))
    try:
        world.run()
        assert stopped == [True] and world.seq == 240
        assert reply.get_nowait()["seq"] == 1 and reply.empty()
        assert engine.sim_time == pytest.approx(1)
        assert len(world.history) == 240 and 1 < sum(renders) < 60
        assert all(count == sum(renders) for count in world.history[-1]["scene"]["frame_counts"].values())
        if render_cost <= 0.060:
            assert clock - 10 == pytest.approx(1, abs=render_cost + 0.01)
        if render_cost == 0.010:
            assert sum(renders) == pytest.approx(30, abs=1)
    finally:
        world.listener.close()
