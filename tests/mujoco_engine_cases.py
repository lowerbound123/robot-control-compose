"""Opt-in native MuJoCo checks. Uses real physics and OpenGL with local test geometry only."""

import json
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from xml.etree import ElementTree as ET

import mujoco
import numpy as np
from rc_connector_sdk.actions import TargetRejected, arm_targets
from rc_sim.assets import hashes, signature
from rc_sim.driver import SimulationRobot
from rc_sim.model import CAMERAS, JOINTS
from simulation_helpers import ROOT, geometry, module


class NativeMuJoCo(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.adapter = module("mujoco")
        tmp = tempfile.TemporaryDirectory(dir="/tmp")
        cls.addClassCleanup(tmp.cleanup)
        source = Path(tmp.name) / "mujoco"
        work = source / ".cache/build"
        spec = geometry(work)
        spec.update(engine="mujoco", version=mujoco.__version__, resolution=[160, 120], scene="scene.xml")
        # Replace the offline fixture's placeholder meshes with real collision primitives.
        root = cls.adapter.build_xml(work, spec)
        root.remove(root.find("asset"))
        for geom in root.findall(".//geom[@mesh]"):
            del geom.attrib["mesh"]
            geom.attrib.update(type="sphere", size=".02")
        ET.ElementTree(root).write(work / spec["scene"])
        spec["files"] = hashes(work)
        digest = signature(spec)
        (work / "manifest.json").write_text(json.dumps(spec))
        cls.folder = work.rename(work.parent / digest)
        (work.parent / "ACTIVE").write_text(digest)
        for name in ("adapter.py", "main.py", "runner.py"):
            shutil.copyfile(ROOT / "connector/mujoco" / name, source / name)
        cls.source, cls.spec = source, spec

    def engine(self):
        engine = self.adapter.Engine(self.folder, self.spec, 240)
        self.addCleanup(engine.close)
        return engine

    def test_integrated_joint_pose_matches_rendered_camera_and_effort(self):
        engine = self.engine()
        home = engine.sample()[0]
        left = home[:8].copy()
        left[0] += 0.12
        engine.apply({"left": left})
        np.testing.assert_array_equal(engine.sample()[0], home)
        for _ in range(12):
            engine.step(False)
        frames = engine.step(True)
        self.assertGreater(engine.sample()[0][0], home[0])
        np.testing.assert_array_equal(engine.data.ctrl[engine.ctrl[8:]], home[8:])
        expected = mujoco.MjData(engine.model)
        expected.qpos[:] = engine.data.qpos
        expected.qvel[:] = engine.data.qvel
        expected.ctrl[:] = engine.data.ctrl
        mujoco.mj_forward(engine.model, expected)
        np.testing.assert_allclose(engine.data.cam_xpos, expected.cam_xpos, atol=1e-10)
        np.testing.assert_allclose(engine.sample()[2], expected.qfrc_actuator[engine.vel], atol=1e-10)
        self.assertEqual(set(frames), set(CAMERAS))
        for camera, pixels in frames.items():
            engine.renderer.update_scene(expected, camera=camera)
            np.testing.assert_array_equal(pixels, engine.renderer.render())

    def test_table_contact_and_camera_motion(self):
        engine = self.engine()
        initial = engine.step(True)["head"]
        for _ in range(180):
            engine.step(False)
        final = engine.step(True)["head"]
        self.assertGreater(int(np.ptp(final)), 0)
        self.assertFalse(np.array_equal(initial, final))
        self.assertAlmostEqual(engine.diagnostics()["cube"][2], self.spec["table"][2] + 0.05, delta=0.003)
        self.assertGreater(engine.diagnostics()["contacts"], 0)

    def test_live_wrong_transmission_fails_before_application(self):
        root = ET.parse(self.folder / "scene.xml")
        actuator = root.find("actuator/position")
        actuator.set("joint", JOINTS[1])
        model = mujoco.MjModel.from_xml_string(ET.tostring(root.getroot(), encoding="unicode"))
        with self.assertRaisesRegex(ValueError, "transmission"):
            self.adapter.Engine.from_live(model, mujoco.MjData(model), None)

    def test_native_subprocess_fifo_rejection_and_read_only_rgb(self):
        robot = SimulationRobot(
            {"simulation": {"mode": "managed", "physics_hz": 240, "camera_hz": 30}}, self.source / "main.py"
        )
        try:
            robot.connect()
            state = robot.read_state()
            targets = arm_targets(self.spec["initial"])
            targets["left"]["values"][0] += 0.05
            robot.execute_arms({"right": targets["right"], "left": targets["left"]})
            first = robot.publication_watermarks()["left"]
            with self.assertRaises(TargetRejected):
                robot.execute_arms({"right": {"mode": "qpos", "values": [10.0] * 7}})
            self.assertGreater(robot.publication_watermarks()["right"], first)
            self.assertEqual(state["world_id"], robot.read_state()["world_id"])
            for _ in range(10):  # more requests than the capacity without lease release
                frames = robot.requested_snapshot(CAMERAS)["frames"]
                self.assertEqual(len({f["sequence"] for f in frames.values()}), 1)
                for camera in CAMERAS:
                    pixels = frames[camera]["image"]
                    self.assertEqual(pixels.shape, (120, 160, 3))
                    self.assertEqual(pixels.dtype, np.uint8)
                    self.assertFalse(pixels.flags.writeable)
        finally:
            robot.close(deadline=time.monotonic() + 5)


if __name__ == "__main__":
    unittest.main(verbosity=2)
