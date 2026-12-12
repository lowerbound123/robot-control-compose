"""Synthetic geometry and engine for tests only. No fake branch in production."""

import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from xml.etree import ElementTree as ET

from rc_sim.assets import hashes, signature
from rc_sim.entry import description
from rc_sim.model import JOINTS

ROOT = Path(__file__).resolve().parents[1]
COMMON = ROOT / "packages/simulation-common/src"
SDK = ROOT / "packages/connector-sdk/src"


def module(engine):
    spec = importlib.util.spec_from_file_location(
        "test_" + engine + "_adapter", ROOT / "connector" / engine / "adapter.py"
    )
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def geometry(folder):
    (folder / "meshes").mkdir(parents=True)
    root = ET.Element("robot", name="ACone")
    add = ET.SubElement
    for name in ("base_link", *(n.replace("joint", "link") for n in JOINTS)):
        link = add(root, "link", name=name)
        inertia = add(link, "inertial")
        add(inertia, "mass", value=".1")
        add(inertia, "origin", xyz="0 0 0", rpy="0 0 0")
        add(inertia, "inertia", ixx=".01", iyy=".01", izz=".01", ixy="0", ixz="0", iyz="0")
        for section in ("visual", "collision"):
            container = add(link, section)
            add(add(container, "geometry"), "mesh", filename=f"meshes/{name}.STL")
            if section == "visual":
                add(add(container, "material"), "color", rgba="1 1 1 1")
        (folder / "meshes" / (name + ".STL")).write_text("synthetic geometry")
    for i, name in enumerate(JOINTS):
        n = i % 8
        j = add(root, "joint", name=name, type="revolute" if n < 6 else "prismatic")
        prev = "base_link" if not n else JOINTS[i - 1 if n < 7 else i - 2].replace("joint", "link")
        add(j, "parent", link=prev)
        add(j, "child", link=name.replace("joint", "link"))
        add(j, "origin", xyz="0 .2 0" if i == 0 else "0 -.2 0" if i == 8 else ".1 0 0")
        add(j, "axis", xyz=["0 0 1", "0 1 0", "0 -1 0", "0 1 0", "0 0 1", "1 0 0", "0 1 0", "0 -1 0"][n])
        add(j, "limit", lower="-3" if n < 6 else "0", upper="3" if n < 6 else ".044", effort="10")
    ET.ElementTree(root).write(folder / "acone.urdf")
    shutil.copyfile(COMMON / "rc_sim/acone.json", folder / "calibration.json")
    return description(folder)


def simulated_source(root, engine, mode):
    source = root / engine
    folder = source / ".cache" / "temp"
    spec = geometry(folder)
    for name in ("main.py", "runner.py"):
        shutil.copy(ROOT / "connector" / engine / name, source)
    # Injection is confined to a temporary test checkout.
    shutil.copy(ROOT / "tests/simulation_stub.py", source / "adapter.py")
    scene = "scene.xml" if engine == "mujoco" else "scene.usda"
    (folder / scene).touch()
    spec.update(engine=engine, scene=scene, files=hashes(folder), version="test-only", resolution=[10, 6])
    digest = signature(spec)
    (folder / "manifest.json").write_text(json.dumps(spec))
    folder.rename(folder.parent / digest)
    (folder.parent / "ACTIVE").write_text(digest)
    config = dict(
        simulation=dict(mode=mode, physics_hz=120, camera_hz=30, accept_eula=True),
        connect_timeout_s=6,
        close_timeout_s=3,
        reconnect_attempts=0,
    )
    (source / "device.yaml").write_text(json.dumps(config))
    return config


def external(source):
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(COMMON), str(SDK)]))
    worker = subprocess.Popen([sys.executable, str(source / "runner.py"), "serve"], env=env)
    deadline = time.monotonic() + 5
    while not (source / ".cache/bridge.sock").exists():
        if time.monotonic() > deadline or worker.poll() is not None:
            worker.terminate()
            worker.wait(3)
            raise RuntimeError("test bridge did not start")
        time.sleep(0.02)
    return worker
