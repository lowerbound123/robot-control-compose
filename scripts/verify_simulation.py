#!/usr/bin/env python3
"""Run one isolated ACOne engine check. No access to RC, ROS or hardware endpoints."""

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


@contextmanager
def client_for(source, cfg):
    from rc_connector_sdk.client import ConnectorClient

    with tempfile.TemporaryDirectory(dir="/tmp") as temp:
        address = temp + "/verify"
        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "rc_connector_sdk",
                "--source",
                str(source / "main.py"),
                "--socket",
                address,
                "--config-json",
                json.dumps(cfg),
            ]
        )
        try:
            deadline = time.monotonic() + cfg["connect_timeout_s"] + 5
            while not Path(address + ".ready").exists():
                require(proc.poll() is None and time.monotonic() < deadline, "connector failed to start")
                time.sleep(0.05)
            client = ConnectorClient(address, deadline=deadline)
            try:
                require(client.info.get("target_rejection_v1"), "missing rejection capability")
                yield client
                require(client.describe()["leases"] == 0, "unreleased image leases")
            finally:
                client.close(timeout=cfg["close_timeout_s"])
            require(proc.wait(timeout=cfg["close_timeout_s"]) == 0, "unclean connector shutdown")
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(6)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


def check_real(source, mode, report):
    import numpy as np
    from rc_connector_sdk.actions import arm_targets, valid_rejection
    from rc_connector_sdk.images import map_images
    from rc_sim.assets import selected
    from rc_sim.model import CAMERAS, RobotSpec, rotation_error, xyz_matrix
    from robot_control.direct_config import DEFAULTS

    _, spec = selected(source)
    require(spec["engine"] in ("mujoco", "isaacsim") and spec["version"], "unknown scene")
    robot = RobotSpec(spec)
    config = dict(
        simulation=dict(mode=mode, verification=True, physics_hz=240, camera_hz=30, digest=spec["digest"]),
        connect_timeout_s=420,
        close_timeout_s=30,
    )
    if mode == "external":
        require(
            (source / ".cache/verify.sock").is_socket() and not (source / ".cache/verify.sock").is_symlink(),
            "start a separate external bridge with serve --verification first",
        )
    timings = []
    report.update(
        digest=spec["digest"],
        engine_version=spec["version"],
        resolution=spec["resolution"],
        motion_limits=DEFAULTS,
        receipts_ms=timings,
        residuals=[],
    )
    if source.name == "mujoco":
        report["render_profile"] = spec.get("mujoco_render", "standard")
        report["gl_backend"] = os.getenv("MUJOCO_GL", "default") if mode == "managed" else "external"
    started = time.monotonic()

    def read():
        r = client.get_state()
        require(not r["state_error"], r["state_error"])
        state = r["state"]
        sim = state["simulation"]
        require(
            sim["engine"] == source.name and sim["mode"] == mode and sim["digest"] == spec["digest"],
            "wrong engine, mode or scene",
        )
        require(
            all(
                len(state[k]) == 14 and np.isfinite(state[k]).all() for k in ("qpos", "qvel", "effort", "eef")
            ),
            "invalid feedback",
        )
        require(max(state["feedback_age_s"].values()) <= DEFAULTS["feedback_max_age_s"], "stale feedback")
        return state

    def camera_sample():
        batch = client.get_images(CAMERAS)
        try:
            require(not batch["errors"] and set(batch["images"]) == set(CAMERAS), "missing camera")
            with map_images(batch["images"]) as arrays:
                for name in CAMERAS:
                    require(
                        arrays[name].shape == (*reversed(spec["resolution"]), 3)
                        and arrays[name].dtype == np.uint8
                        and not arrays[name].flags.writeable,
                        f"invalid camera {name}",
                    )
                    require(time.monotonic() - batch["metadata"][name]["received"] <= 2.0, "stale camera")
            return batch["metadata"]
        finally:
            if batch.get("lease_id"):
                client.release_images([batch["lease_id"]])

    def send(targets, *, rejected=False):
        start = time.monotonic()
        request = client.submit(targets)
        while time.monotonic() - start < 5:
            res = client.poll_results()
            if res:
                (result,) = res
                timings.append(1000 * (time.monotonic() - start))
                require(result["id"] == request, "wrong receipt")
                if rejected:
                    require(valid_rejection(result, targets), "expected clean pre-publication rejection")
                else:
                    require(result["success"], result["error"])
                return result
            time.sleep(0.001)
        raise TimeoutError("missing receipt")

    def settle(targets):
        receipt = send(targets)
        previous = max(receipt["feedback_watermarks"].values())
        consecutive = 0
        errors = {}
        deadline = time.monotonic() + DEFAULTS["step_timeout_s"]
        while time.monotonic() < deadline:
            time.sleep(0.01)
            state = read()
            if state["seq"] <= previous:
                continue
            previous = state["seq"]
            errors = {}
            for arm, target in targets.items():
                start = 0 if arm == "left" else 7
                goal = np.array(target["values"])
                qpos = target["mode"] == "qpos"
                actual = np.array(state["qpos" if qpos else "eef"][start : start + 7])
                errors[arm + "_gripper"] = abs(goal[6] - actual[6]) / DEFAULTS["gripper_tolerance"]
                if qpos:
                    errors[arm + "_joint"] = max(abs(goal[:6] - actual[:6])) / DEFAULTS["joint_tolerance_rad"]
                else:
                    errors[arm + "_position"] = (
                        np.linalg.norm(goal[:3] - actual[:3]) / DEFAULTS["position_tolerance_m"]
                    )
                    errors[arm + "_rotation"] = (
                        np.linalg.norm(rotation_error(xyz_matrix(goal[3:6]) @ xyz_matrix(actual[3:6]).T))
                        / DEFAULTS["rotation_tolerance_rad"]
                    )
            consecutive = consecutive + 1 if max(errors.values()) <= 1 else 0
            if consecutive >= DEFAULTS["settle_observations"]:
                report["residuals"].append(dict(relative_to_tolerance=errors, sequence=previous))
                return state
        raise TimeoutError(f"failed to settle: {errors}")

    with client_for(source, config) as client:
        initial = read()
        report["startup_s"] = time.monotonic() - started
        report["session"] = initial["simulation"]
        world = initial["world_id"]
        frames = camera_sample()
        values = list(spec["initial"])
        # Poll during the submission burst so that receipt latency does not
        # include the remainder of a fixed 12-command sleep.
        batch, sent, applied = {}, [], []
        while len(sent) < 12 or batch:
            stamp = time.monotonic()
            if len(sent) < 12 and (not sent or stamp - sent[-1] >= 1 / 30):
                batch[client.submit(arm_targets(values))] = stamp
                sent.append(stamp)
            for response in client.poll_results():
                require(response["success"], response["error"])
                require(response["id"] == next(iter(batch), None), "out-of-order hold receipt")
                timings.append(1000 * (time.monotonic() - batch.pop(response["id"])))
                applied.append(response["events"][0]["monotonic_ns"] / 1e9)
            require(not batch or time.monotonic() - next(iter(batch.values())) < 5, "hold batch timed out")
            time.sleep(0.001)
        report["submit_hz"] = (len(sent) - 1) / (sent[-1] - sent[0])
        report["hold_applied_hz"] = (len(applied) - 1) / (applied[-1] - applied[0])
        if source.name == "mujoco":
            baseline = read()
            time.sleep(2)
            final = read()
            elapsed = final["received"] - baseline["received"]
            require(elapsed > 0 and final["sim_time"] > baseline["sim_time"], "physics did not advance")
            report["throughput"] = dict(
                elapsed_s=elapsed,
                physics_hz=(final["seq"] - baseline["seq"]) / elapsed,
                realtime_ratio=(final["sim_time"] - baseline["sim_time"]) / elapsed,
                camera_hz={
                    name: (final["scene"]["frame_counts"][name] - baseline["scene"]["frame_counts"][name])
                    / elapsed
                    for name in CAMERAS
                },
            )
            require(min(report["throughput"]["camera_hz"].values()) > 0, "camera stalled")
        values[0] += 0.06
        values[6] = -2.6
        state = settle(arm_targets(values))
        require(abs(state["qpos"][0] - spec["initial"][0]) > 0.01, "no physical response")
        mixed = arm_targets(values)
        values[7] -= 0.05
        mixed["right"] = dict(mode="epos", values=[*robot.arms["right"].fk(values[7:13]), values[13]])
        settle({"right": mixed["right"], "left": mixed["left"]})
        before = read()
        send(
            {
                "left": dict(mode="qpos", values=list(spec["initial"][:7])),
                "right": dict(mode="epos", values=[10.0, 10.0, 10.0, 0.0, 0.0, 0.0, -1.0]),
            },
            rejected=True,
        )
        after = read()
        require(after["world_id"] == world and before["simulation"] == after["simulation"], "scene reset")
        require(abs(after["qpos"][0] - values[0]) < 0.02, "partial publication")
        settle(arm_targets(after["eef"], "epos"))
        settle(arm_targets(spec["initial"]))
        time.sleep(0.15)
        current = camera_sample()
        report["cameras"] = {}
        for camera in CAMERAS:
            gap = current[camera]["timestamp"] - frames[camera]["timestamp"]
            require(
                gap > 0 and current[camera]["sequence"] > frames[camera]["sequence"], "camera did not advance"
            )
            report["cameras"][camera] = dict(elapsed_s=gap, sequence=current[camera]["sequence"])
        report["scene"] = read()["scene"]
        cube_z = report["scene"]["cube"][2]
        require(abs(cube_z - (spec["table"][2] + 0.05)) < 0.012, "cube did not settle on table")
        report["receipt_p95_ms"] = float(np.percentile(timings, 95))
    with client_for(source, config) as client:
        final = read()
        require((final["world_id"] == world) == (mode == "external"), "unexpected world lifetime")
        require(final["simulation"]["session"] != report["session"]["session"], "old session reused")


def docker_command(engine, mode, evidence):
    source = ROOT / "connector" / engine
    cmd = [
        "docker",
        "run",
        "--rm",
        "--shm-size",
        "512m",
        "--user",
        f"{os.getuid()}:{os.getgid()}",
        "-e",
        "HOME=/tmp",
        "-e",
        "PYTHONPATH=/sdk:/common:/src:/opt/rc-kit",
        "-v",
        f"{source}:/workspace/connector/{engine}:ro",
        "-v",
        f"{ROOT}/packages/simulation-common/src:/common:ro",
        "-v",
        f"{ROOT}/packages/connector-sdk/src:/sdk:ro",
        "-v",
        f"{ROOT}/src:/src:ro",
        "-v",
        f"{Path(__file__).resolve()}:/workspace/scripts/verify_simulation.py:ro",
        "-v",
        f"{evidence}:/evidence",
    ]
    if engine == "isaacsim" and mode == "managed":
        require(os.environ.get("ACCEPT_EULA") == "Y", "explicit NVIDIA EULA acceptance required")
        cmd.extend(
            [
                "--gpus",
                "all",
                "-e",
                "ACCEPT_EULA",
                "-e",
                "NVIDIA_DRIVER_CAPABILITIES=all",
                "-e",
                "RC_SIM_PYTHON=/isaac-sim/python.sh",
            ]
        )
    cmd.extend(
        [
            "--entrypoint",
            "python3",
            f"robot-control-compose-{engine}-connector:local",
            "/workspace/scripts/verify_simulation.py",
            "--engine",
            engine,
            "--mode",
            mode,
            "--inside",
        ]
    )
    return cmd


def run(args):
    stamp = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    evidence = ROOT / "dist/verification" / ("simulation-" + stamp)
    evidence.mkdir(parents=True)
    print("Evidence:", evidence, flush=True)
    env = None
    if args.native:
        from mujoco_native import environment

        env = environment(sys.platform, False, os.environ)
        cmd = [
            sys.executable,
            str(Path(__file__).resolve()),
            "--engine",
            args.engine,
            "--mode",
            args.mode,
            "--inside",
            str(evidence),
        ]
    else:
        cmd = docker_command(args.engine, args.mode, evidence)
    revision = None
    if (ROOT / ".git").exists():
        revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    report = dict(
        engine=args.engine,
        mode=args.mode,
        revision=revision,
        native=args.native,
    )
    (evidence / "request.json").write_text(json.dumps(report))
    with (evidence / "run.log").open("w") as output:
        subprocess.run(cmd, env=env, stdout=output, stderr=subprocess.STDOUT, check=True, timeout=1500)
    result = json.loads((evidence / "result.json").read_text())
    require(result["status"] == "passed", "incomplete verification")
    print("Passed", args.engine, args.mode, result.get("throughput", {}))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--engine", choices=["mujoco", "isaacsim"], required=True)
    cli.add_argument("--mode", choices=["managed", "external"], required=True)
    cli.add_argument(
        "--native", action="store_true", help="run MuJoCo in this Python environment without Docker"
    )
    cli.add_argument("--inside", type=Path, nargs="?", const=Path("/evidence"), help=argparse.SUPPRESS)
    args = cli.parse_args()
    if args.native and args.engine != "mujoco":
        cli.error("native verification is only available for MuJoCo")
    if not args.inside:
        run(args)
    else:
        report = dict(engine=args.engine, mode=args.mode, platform=platform.platform(), status="failed")
        try:
            check_real(ROOT / "connector" / args.engine, args.mode, report)
            report["status"] = "passed"
        except Exception as exc:
            report["error"] = str(exc)
            raise
        finally:
            (args.inside / "result.json").write_text(json.dumps(report, indent=2))
