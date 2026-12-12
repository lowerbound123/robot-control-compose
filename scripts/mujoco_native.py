#!/usr/bin/env python3
"""Run the source MuJoCo connector locally, independently of RC and Docker."""

import argparse
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "connector/mujoco"
VENV = ROOT / ".cache/mujoco" / f"{sys.platform}-{platform.machine()}"


def setup():
    """Only this command may install dependencies. Never reuse the RC environment."""
    python = VENV / "bin/python"
    uv = shutil.which("uv")
    if not python.is_file():
        if uv:
            subprocess.run([uv, "venv", "--no-project", "--python", "3.11", VENV], check=True)
        elif (3, 10) <= sys.version_info[:2] <= (3, 12):
            subprocess.run([sys.executable, "-m", "venv", VENV], check=True)
        else:
            raise SystemExit("Install uv or run setup with Python 3.10–3.12 and venv.")
    installer = [uv, "pip", "install", "--python", python] if uv else [python, "-m", "pip", "install"]
    subprocess.run([*installer, "-r", SOURCE / "requirements.lock"], check=True)
    print(f"MuJoCo environment ready in {VENV}")


def environment(system, gui, inherited):
    env = inherited.copy()
    env.pop("PYTHONHOME", None)
    env.pop("RC_SIM_PYTHON", None)
    env["PYTHONPATH"] = os.pathsep.join(
        str(ROOT / p) for p in ("packages/simulation-common/src", "packages/connector-sdk/src", "src")
    )
    env["PYTHONNOUSERSITE"] = "1"
    env.pop("PYOPENGL_PLATFORM", None)
    if system == "darwin":
        env["MUJOCO_GL"] = "cgl"
    elif system == "linux":
        backend = "glfw" if gui else env.get("MUJOCO_GL") or "osmesa"
        env["MUJOCO_GL"] = backend
        if backend in ("osmesa", "egl"):
            env["PYOPENGL_PLATFORM"] = backend
    else:
        raise SystemExit("Native MuJoCo requires macOS or Linux.")
    return env


def parse_args(argv):
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="action", required=True)
    commands.add_parser("setup", help="install the connector lockfile in a dedicated environment")
    tests = commands.add_parser("test", help="run real MuJoCo with generated geometry, offline")
    tests.add_argument("-k", metavar="PATTERN", help="select native tests by name")
    prepare = commands.add_parser("prepare", help="prepare ACOne using the pinned archive")
    prepare.add_argument("--archive", type=Path, help="local 7z file for offline use")
    prepare.add_argument("--calibration", type=Path)
    prepare.add_argument("--force", action="store_true")
    prepare.add_argument("--fast-render", action="store_true", help="disable shadows and offscreen MSAA")
    serve = commands.add_parser("serve", help="run the local ACOne bridge until stopped")
    serve.add_argument("--gui", action="store_true", help="open the interactive 3D viewer")
    serve.add_argument("--verification", action="store_true", help="use an isolated verification socket")
    serve.add_argument("--physics-hz", type=float, default=240)
    serve.add_argument("--camera-hz", type=float, default=30)
    verify = commands.add_parser("verify", help="check the ACOne scene through an independent SDK process")
    verify.add_argument("--mode", choices=("managed", "external"), default="managed")
    options = cli.parse_args(argv)
    if options.action == "serve" and not 0 < options.camera_hz <= options.physics_hz <= 2000:
        cli.error("expected 0 < camera-hz <= physics-hz <= 2000")
    return options


def command(options, system):
    gui = options.action == "serve" and options.gui
    launcher = VENV / "bin" / ("mjpython" if gui and system == "darwin" else "python")
    if options.action == "serve":
        cmd = [
            launcher,
            SOURCE / "runner.py",
            "serve",
            "--physics-hz",
            str(options.physics_hz),
            "--camera-hz",
            str(options.camera_hz),
        ]
        if gui:
            cmd.append("--gui")
        if options.verification:
            cmd.append("--verification")
        return cmd
    if options.action == "test":
        return [launcher, ROOT / "tests/mujoco_engine_cases.py"] + (["-k", options.k] if options.k else [])
    script = ROOT / "scripts" / f"{options.action}_simulation.py"
    cmd = [launcher, script, "--native", "--engine", "mujoco"]
    if options.action == "verify":
        return [*cmd, "--mode", options.mode]
    if options.archive:
        cmd.extend(["--archive", options.archive])
    if options.calibration:
        cmd.extend(["--calibration", options.calibration])
    if options.force:
        cmd.append("--force")
    if options.fast_render:
        cmd.append("--fast-render")
    return cmd


def main():
    options = parse_args(sys.argv[1:])
    if options.action == "setup":
        setup()
        return
    args = command(options, sys.platform)
    if not args[0].is_file():
        raise SystemExit(f"Missing {args[0]}. Run python3 scripts/mujoco_native.py setup first.")
    if options.action in ("serve", "verify") and not (SOURCE / ".cache/ACTIVE").is_file():
        raise SystemExit("No active ACOne scene. Run python3 scripts/mujoco_native.py prepare first.")
    env = environment(sys.platform, options.action == "serve" and options.gui, os.environ)
    os.execve(args[0], args, env)


if __name__ == "__main__":
    main()
