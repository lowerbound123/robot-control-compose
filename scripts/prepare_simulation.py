#!/usr/bin/env python3
"""Explicit ACOne preparation. Downloads are never part of startup or setup."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[1]
COMMON = ROOT / "packages/simulation-common/src"
SDK = ROOT / "packages/connector-sdk/src"
sys.path.insert(0, str(COMMON))
from rc_sim.assets import hashes, selected, signature

REVISION = "a45e8dbb4b1844ae7aef62d16182e5f1724da6d3"
ARCHIVE = "645ad9df9f194d9785fb3ae7a2a31f3b7183fd801ea311b6d80b917bf4bf7b3f"
URL = (
    f"https://raw.githubusercontent.com/ARXroboticsX/ARX_Model/{REVISION}/"
    "AC%20one/URDF/%E6%97%A0%E6%89%8B%E6%9F%84AC%20one.7z"
)


def acquire(local=None):
    path = Path(local) if local else ROOT / "cache/simulation" / (ARCHIVE + ".7z")
    if not path.is_file() and not local:
        path.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(URL, timeout=60) as response:
            content = response.read(8 * 1024**2 + 1)
        if sha256(content).hexdigest() != ARCHIVE:
            raise ValueError("unexpected ACOne download digest")
        temp = path.with_suffix("." + uuid.uuid4().hex)
        temp.write_bytes(content)
        temp.replace(path)
    if path.stat().st_size > 8 * 1024**2 or sha256(path.read_bytes()).hexdigest() != ARCHIVE:
        raise ValueError("ACOne archive SHA-256 mismatch")
    return path.resolve()


def extract(archive, work):
    # Extract only known members to fixed destinations, never paths from the archive.
    tar = shutil.which("bsdtar") or "tar"
    (work / "meshes").mkdir()
    parts = ["base_link"] + [
        f"{side}_link{i + n}" for side, n in [("left", 0), ("right", 10)] for i in range(1, 9)
    ]
    for member in ["urdf/ACone.urdf", *(f"meshes/{p}.STL" for p in parts)]:
        payload = subprocess.check_output([tar, "-xOf", str(archive), "--", "ACone/" + member], timeout=45)
        if not payload:
            raise ValueError(f"missing {member}")
        if member.endswith(".urdf"):
            payload = payload.replace(b"package://ACone/meshes/", b"meshes/")
            member = "acone.urdf"
        (work / member).write_bytes(payload)


def convert(engine, source, work, native):
    if native:
        env = dict(
            os.environ, PYTHONPATH=os.pathsep.join([str(COMMON), str(SDK), os.getenv("PYTHONPATH", "")])
        )
        subprocess.run(
            [sys.executable, str(source / "runner.py"), "convert", "--work", str(work)], check=True, env=env
        )
        return
    isaac = engine == "isaacsim"
    cmd = [
        "docker",
        "run",
        "--rm",
        "--user",
        f"{os.getuid()}:{os.getgid()}",
        "-e",
        "HOME=/tmp",
        "-e",
        "PYTHONPATH=/common:/sdk:/opt/rc-kit",
        "-v",
        f"{COMMON}:/common:ro",
        "-v",
        f"{SDK}:/sdk:ro",
        "-v",
        f"{source}:/source/{engine}:ro",
        "-v",
        f"{work}:/work",
    ]
    if isaac:
        if os.environ.get("ACCEPT_EULA") != "Y":
            raise RuntimeError("Isaac Sim requires explicit NVIDIA EULA acceptance before conversion")
        cmd.extend(["--gpus", "all", "-e", "ACCEPT_EULA"])
    cmd.extend(
        [
            "--entrypoint",
            "/isaac-sim/python.sh" if isaac else "python3",
            f"robot-control-compose-{engine}-connector:local",
            f"/source/{engine}/runner.py",
            "convert",
            "--work",
            "/work",
        ]
    )
    subprocess.run(cmd, check=True)


def prepare(engine, archive=None, native=False, calibration=None, force=False, fast_render=False):
    if fast_render and engine != "mujoco":
        raise ValueError("--fast-render applies only to MuJoCo")
    source = ROOT / "connector" / engine
    pack = source / ".cache"
    if pack.is_symlink():
        raise ValueError("unsafe simulation cache")
    pack.mkdir(mode=0o700, exist_ok=True)
    template = Path(calibration) if calibration else COMMON / "rc_sim" / "acone.json"
    payload = template.read_bytes()
    if fast_render:
        settings = json.loads(payload)
        settings["mujoco_render"] = "fast"
        payload = json.dumps(settings, allow_nan=False, indent=2).encode()
    inputs = dict(
        revision=REVISION,
        archive_sha256=ARCHIVE,
        engine=engine,
        calibration=sha256(payload).hexdigest(),
        converter=signature(
            {
                p.name: sha256(p.read_bytes()).hexdigest()
                for p in [
                    *source.glob("*.py"),
                    *(COMMON / "rc_sim").glob("*.py"),
                    source / "Dockerfile",
                    source / "requirements.lock",
                ]
            }
        ),
    )
    if not force and not archive and (pack / "ACTIVE").exists():
        folder, current = selected(source)
        if current["inputs"] == inputs:
            return folder
    original = acquire(archive)
    with tempfile.TemporaryDirectory(dir=pack) as tmp:
        work = Path(tmp) / "scene"
        work.mkdir()
        extract(original, work)
        (work / "calibration.json").write_bytes(payload)
        convert(engine, source, work, native)
        spec = json.loads((work / "model.json").read_text())
        if not (work / spec["scene"]).is_file() or set(spec["cameras"]) != {
            "head",
            "left_wrist",
            "right_wrist",
        }:
            raise ValueError("incomplete scene")
        spec.update(inputs=inputs, engine=engine, files=hashes(work))
        digest = signature(spec)
        (work / "manifest.json").write_text(json.dumps(spec, indent=2, allow_nan=False))
        if not (pack / digest).exists():
            work.rename(pack / digest)
        folder, _ = selected(source, digest)
        active = Path(tmp) / "ACTIVE"
        active.write_text(digest)
        active.replace(pack / "ACTIVE")
        return folder


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--engine", choices=["mujoco", "isaacsim"], required=True)
    cli.add_argument("--archive", type=Path, help="offline copy of the pinned ACOne .7z")
    cli.add_argument("--calibration", type=Path)
    cli.add_argument("--native", action="store_true", help="use this engine Python instead of Docker")
    cli.add_argument("--force", action="store_true")
    cli.add_argument("--fast-render", action="store_true", help="disable MuJoCo shadows and offscreen MSAA")
    print(prepare(**vars(cli.parse_args())))
