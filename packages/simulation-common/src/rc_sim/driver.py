"""Thin SDK driver. The physics process can outlive this connector."""

from collections import deque
import copy
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid

from rc_connector_sdk.actions import ARMS, TargetRejected
from rc_connector_sdk.wire import receive_message, send_message

from .assets import selected
from .model import CAMERAS
from .transport import images, receive_fd


class SimulationRobot:
    target_rejection_v1 = True
    close_with_deadline = True
    camera_topics = dict(zip(CAMERAS, CAMERAS))

    def __init__(self, config, source):
        self.source = Path(source).resolve().parent
        self.config = config
        self.sim = config["simulation"]
        self.mode = self.sim["mode"]
        if self.mode not in ("managed", "external"):
            raise ValueError("invalid simulation mode")
        self.lock = threading.Lock()
        self.history = {arm: deque(maxlen=512) for arm in ARMS}
        self.sequence = self.serial = 0
        self.cmd = self.query = self.process = self.tmp = None
        self.session = uuid.uuid4().hex
        self.watermarks = {}
        self.observer = None
        self.state = None

    def connect(self, cancel_event=None):
        deadline = time.monotonic() + self.config.get("connect_timeout_s", 30)
        _, spec = selected(self.source, self.sim.get("digest"))
        self.digest = spec["digest"]
        if self.mode == "managed":
            self.tmp = tempfile.TemporaryDirectory(prefix="acs-", dir="/tmp")
            endpoint = Path(self.tmp.name) / "bridge.sock"
            python = os.environ.get("RC_SIM_PYTHON", sys.executable)
            self.process = subprocess.Popen(
                [
                    python,
                    str(self.source / "runner.py"),
                    "serve",
                    "--managed",
                    "--endpoint",
                    str(endpoint),
                    "--digest",
                    spec["digest"],
                    "--physics-hz",
                    str(self.sim["physics_hz"]),
                    "--camera-hz",
                    str(self.sim["camera_hz"]),
                ]
            )
        else:
            endpoint = (
                self.source / ".cache" / ("verify.sock" if self.sim.get("verification") else "bridge.sock")
            )
        self.cmd = socket.socket(socket.AF_UNIX)
        self.cmd.settimeout(3.0)

        def check():
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("simulation startup cancelled")
            if self.process is not None and self.process.poll() is not None:
                raise RuntimeError(f"simulation exited with code {self.process.returncode}")
            if time.monotonic() >= deadline:
                raise TimeoutError("simulation handshake/first frames timed out")

        while True:
            check()
            try:
                self.cmd.connect(str(endpoint))
                break
            except (FileNotFoundError, ConnectionRefusedError):
                time.sleep(0.025)
        hello = dict(
            engine=self.source.name,
            digest=spec["digest"],
            session=self.session,
            version=1,
            verification=self.mode == "external" and self.sim.get("verification") is True,
        )
        send_message(self.cmd, hello)
        result = receive_message(self.cmd)
        if result != hello:
            raise RuntimeError(result.get("error", "simulation handshake mismatch"))
        self.query = socket.socket(fileno=receive_fd(self.cmd))
        self.query.settimeout(3.0)
        while True:
            check()
            if self._update():
                break
            time.sleep(0.01)

    def _update(self):
        send_message(self.query, {"op": "state", "since": self.sequence})
        message = receive_message(self.query)
        for sample in message["samples"]:
            for i, arm in enumerate(ARMS):
                span = slice(i * 7, i * 7 + 7)
                self.history[arm].append(
                    dict(
                        seq=sample["seq"],
                        received=sample["received"],
                        qpos=sample["qpos"][span],
                        epos=sample["eef"][span],
                    )
                )
        self.state = message["state"]
        if self.state is None:
            return False
        self.sequence = self.state["seq"]
        now = time.monotonic()
        return now - self.state["received"] <= self.config.get("feedback_timeout_s", 2) and all(
            k in message["frames"] and now - message["frames"][k] <= self.config.get("camera_timeout_s", 2)
            for k in CAMERAS
        )

    def read_state(self):
        with self.lock:
            self._update()
            age = time.monotonic() - self.state["received"]
            return dict(
                self.state,
                feedback_age_s={a: age for a in ARMS},
                simulation=dict(
                    engine=self.source.name, mode=self.mode, session=self.session, digest=self.digest
                ),
            )

    def feedback_since(self, arm, seq):
        with self.lock:
            return [v for v in self.history[arm] if v["seq"] > seq]

    def recording_snapshot(self):
        with self.lock:
            return {"state": copy.deepcopy(self.state), "frames": {}}

    def requested_snapshot(self, cameras):
        with self.lock:
            return images(self.query, cameras)

    def set_command_observer(self, callback):
        self.observer = callback

    def execute_arms(self, targets):
        self.serial += 1
        self.watermarks = {}
        send_message(self.cmd, dict(session=self.session, id=self.serial, targets=targets))
        result = receive_message(self.cmd)
        if result.get("id") != self.serial or result.get("session") != self.session:
            raise RuntimeError("incorrect simulation application receipt")
        if type(result.get("seq")) is not int:
            raise RuntimeError("missing physics feedback boundary")
        self.watermarks = {a: result["seq"] for a in ARMS}
        if "rejection" in result:
            detail = result["rejection"]
            if set(result) != {"rejection", "error", "id", "session", "seq", "timestamp_ns", "monotonic_ns"}:
                raise RuntimeError("ambiguous simulation rejection")
            raise TargetRejected(detail["code"], detail["arm"], result["error"])
        applied = result.get("applied")
        if (
            set(result) != {"applied", "id", "session", "seq", "timestamp_ns", "monotonic_ns"}
            or not isinstance(applied, list)
            or len(applied) != len(targets)
            or not all(isinstance(arm, str) for arm in applied)
            or set(applied) != set(targets)
        ):
            raise RuntimeError("missing complete simulation application receipt")
        for arm, target in targets.items():
            if self.observer:
                self.observer(
                    dict(
                        arm=arm,
                        mode=target["mode"],
                        values7=target["values"],
                        timestamp_ns=result["timestamp_ns"],
                        monotonic_ns=result["monotonic_ns"],
                    )
                )

    def publication_watermarks(self):
        return self.watermarks

    def close(self, *, deadline):
        detached = False
        try:
            if self.query:
                self.cmd.settimeout(max(0.001, deadline - time.monotonic()))
                send_message(self.cmd, {"op": "detach"})
                if receive_message(self.cmd) != {"detached": True}:
                    raise RuntimeError("simulation detach unconfirmed")
                detached = True
        finally:
            for conn in (self.query, self.cmd):
                if conn:
                    conn.close()
            try:
                if self.process:
                    if not detached and self.process.poll() is None:
                        self.process.terminate()
                    try:
                        rc = self.process.wait(timeout=max(0.0, deadline - time.monotonic() - 0.1))
                    except subprocess.TimeoutExpired:
                        self.process.kill()
                        self.process.wait(timeout=max(0.001, deadline - time.monotonic()))
                        raise
                    if rc:
                        raise RuntimeError(f"simulation worker exited with {rc}")
            finally:
                if self.tmp:
                    self.tmp.cleanup()
