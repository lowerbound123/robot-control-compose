"""Shared CLI used from each source's runner.py. No simulator imports on the SDK path."""

import argparse
import json
import signal
from pathlib import Path

import numpy as np
from rc_connector_sdk.actions import arm_targets

from .assets import selected
from .model import CAMERAS, RobotSpec, read_chain, vector


def attach_external(source, engine, *, camera_hz=30, physics_hz=240):
    """For apps that already own the engine, call before_step/after_step on its main thread."""
    from .bridge import Bridge

    folder, spec = selected(source)
    bridge = Bridge(engine, spec, folder.parent / "bridge.sock", camera_hz=camera_hz, physics_hz=physics_hz)
    bridge.start()
    return bridge


def camera_axes(camera):
    def unit(x):
        length = np.linalg.norm(x)
        if length < 1e-7:
            raise ValueError("degenerate camera frame")
        return x / length

    z = unit(vector(camera["position"]) - vector(camera["look_at"]))
    x = unit(np.cross(vector(camera["up"]), z))
    return np.array([x, np.cross(z, x), z])


def description(work):
    spec = json.loads((work / "calibration.json").read_text())
    spec["joints"] = read_chain(work / "acone.urdf")
    if set(spec["cameras"]) != set(CAMERAS):
        raise ValueError("three ACOne camera definitions required")
    for c in spec["cameras"].values():
        camera_axes(c)
        if not 0 < c["fovy"] < 180:
            raise ValueError("invalid fovy")
    w, h = spec["resolution"]
    if any(type(i) is not int or i <= 0 for i in (w, h)) or w * h > 8_000_000:
        raise ValueError("invalid camera resolution")
    for k in ("stiffness", "damping"):
        if (vector(spec[k], 8) <= 0).any():
            raise ValueError("expected positive actuator gains")
    initial = RobotSpec(spec).prepare(arm_targets(spec["initial"]), np.zeros(16))
    spec["home"] = np.concatenate([initial["left"], initial["right"]]).tolist()
    return spec


def main(filename, adapter):
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["convert", "serve"])
    parser.add_argument("--work", type=Path)
    parser.add_argument("--endpoint", type=Path)
    parser.add_argument("--managed", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--digest")
    parser.add_argument("--physics-hz", type=float, default=240.0)
    parser.add_argument("--camera-hz", type=float, default=30.0)
    parser.add_argument("--gui", action="store_true")
    parser.add_argument("--verification", action="store_true", help="isolated external test socket")
    args = parser.parse_args()
    source = Path(filename).resolve().parent
    if args.action == "convert":
        spec = description(args.work)
        adapter.convert(args.work, spec)
        (args.work / "model.json").write_text(json.dumps(spec, allow_nan=False, indent=2))
        return
    from .bridge import Bridge

    folder, spec = selected(source, args.digest)
    endpoint = args.endpoint or source / ".cache" / ("verify.sock" if args.verification else "bridge.sock")
    if endpoint.exists():
        raise RuntimeError(f"simulation endpoint already exists: {endpoint}")
    engine = adapter.Engine(folder, spec, args.physics_hz, args.gui)
    bridge = Bridge(
        engine, spec, endpoint, physics_hz=args.physics_hz, camera_hz=args.camera_hz, managed=args.managed
    )
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: bridge.stop.set())
    bridge.run()
