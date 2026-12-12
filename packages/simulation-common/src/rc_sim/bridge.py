"""Single owner of the physics world. Socket threads never call the engine."""

from contextlib import contextmanager
import os
import queue
import socket
import threading
import time
from collections import deque
from pathlib import Path

import numpy as np
from rc_connector_sdk.actions import ARMS, TargetRejected
from rc_connector_sdk.wire import receive_message, send_message

from .model import CAMERAS, RobotSpec
from .transport import Snapshots, send_fd


class Bridge:
    def __init__(self, engine, spec, endpoint, *, physics_hz=240, camera_hz=30, managed=False):
        if not 0 < camera_hz <= physics_hz <= 2000:
            raise ValueError("invalid physics/camera rate")
        self.engine, self.robot = engine, RobotSpec(spec)
        self.identity = {k: spec[k] for k in ("engine", "digest")}
        self.identity["verification"] = Path(endpoint).name == "verify.sock"
        self.world_id = os.urandom(16).hex()
        self.endpoint = Path(endpoint)
        self.period, self.render_period = 1 / physics_hz, 1 / camera_hz
        self.stop = threading.Event()
        self.managed = managed
        self.commands = queue.Queue(maxsize=1)
        self.lock = threading.Lock()
        self.history = deque(maxlen=512)
        self.frames = {}
        self.frame_counts = dict.fromkeys(CAMERAS, 0)
        self.seq = 0
        self.last_sim_time = None
        self.next_render = None
        self.pool = Snapshots()
        self.listener = socket.socket(socket.AF_UNIX)
        self.connections = set()
        self.pending = None
        self.unconfirmed = None

    def start(self):
        self.listener.bind(str(self.endpoint))
        self.endpoint.chmod(0o600)
        self.listener.listen(2)
        self.listener.settimeout(0.2)
        self.server = threading.Thread(target=self._serve, name="sim-sessions", daemon=True)
        self.server.start()

    def _serve(self):
        while not self.stop.is_set():
            try:
                conn, _ = self.listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            with conn:
                try:
                    self._session(conn)
                except (EOFError, ValueError, OSError, KeyError, RuntimeError, queue.Empty, queue.Full):
                    pass

    def _session(self, conn):
        conn.settimeout(3.0)
        hello = receive_message(conn)
        session = hello["session"]
        if self.unconfirmed is not None:
            if self.unconfirmed.empty():
                send_message(conn, {"error": "previous command still pending"})
                return
            self.unconfirmed = None
        if (
            not isinstance(session, str)
            or len(session) != 32
            or hello != dict(self.identity, session=session, version=1)
        ):
            send_message(conn, {"error": "simulation version, engine or asset digest mismatch"})
            return
        with self._queries(conn, session):
            conn.settimeout(None)
            expected = 1
            while not self.stop.is_set():
                request = receive_message(conn)
                if request == {"op": "detach"}:
                    clean = not any(s == session for s, _, _ in self.pool.leases.values())
                    send_message(conn, {"detached": clean})
                    if self.managed:
                        self.stop.set()
                    return
                if request.get("id") != expected or request.get("session") != session:
                    raise ValueError("stale simulation command")
                done = queue.Queue(maxsize=1)
                self.commands.put_nowait((request["targets"], done))
                try:
                    result = done.get(timeout=5.0)
                except queue.Empty:
                    self.unconfirmed = done
                    return
                send_message(conn, dict(result, id=expected, session=session))
                expected += 1

    @contextmanager
    def _queries(self, conn, session):
        query, remote = socket.socketpair()
        with query, remote:
            with self.lock:
                self.connections.update((conn, query))
                # A persistent external world must produce new observations for
                # every connection, even if the previous session just ended.
                floor = self.seq
            try:
                send_message(conn, dict(self.identity, session=session, version=1))
                send_fd(conn, remote.fileno())
                remote.close()
                reader = threading.Thread(target=self._query, args=(query, session, floor), daemon=True)
                reader.start()
                try:
                    yield query
                finally:
                    try:
                        query.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    reader.join(1)
                    if reader.is_alive():
                        self.stop.set()
            finally:
                with self.lock:
                    self.connections.difference_update((conn, query))

    def _query(self, conn, session, floor):
        try:
            while not self.stop.is_set():
                req = receive_message(conn)
                if req["op"] == "state":
                    with self.lock:
                        since = max(floor, req["since"])
                        result = {
                            "state": self.history[-1]
                            if self.history and self.history[-1]["seq"] > floor
                            else None,
                            "samples": [v for v in self.history if v["seq"] > since],
                            "frames": {
                                k: f["received"] for k, f in self.frames.items() if f["sequence"] > floor
                            },
                        }
                    send_message(conn, result)
                elif req["op"] == "images":
                    with self.lock:
                        frames = {k: self.frames[k] for k in req["cameras"]}
                        if any(f["sequence"] <= floor for f in frames.values()):
                            raise RuntimeError("waiting for first frame in this session")
                    self.pool.publish(conn, session, frames)
                elif req["op"] == "release":
                    self.pool.release(session, req["lease"])
                    send_message(conn, {"released": req["lease"]})
                else:
                    raise ValueError("invalid simulation query")
        except (EOFError, OSError):
            pass
        except Exception as exc:
            try:
                send_message(conn, {"error": str(exc)})
            except OSError:
                pass
        finally:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def tick(self):
        render = self.before_step()
        self.after_step(self.engine.step(render))

    def before_step(self):
        """Apply at most one command. A host with its own loop calls this before stepping."""
        if self.pending is not None or self.stop.is_set():
            raise RuntimeError("simulation step already pending or bridge closed")
        try:
            targets, done = self.commands.get_nowait()
        except queue.Empty:
            done = None
        result = {}
        if done:
            try:
                prepared = self.robot.prepare(targets, self.engine.sample()[0])
            except TargetRejected as exc:
                result = dict(rejection=exc.detail, error=str(exc))
            else:
                # Anything failing from this point on is an unknown publication.
                self.engine.apply(prepared)
                result["applied"] = list(prepared)
        now = time.monotonic()
        if self.next_render is None:
            self.next_render = now
        render = now >= self.next_render
        self.pending = done, result, render
        return render

    def after_step(self, frames=None):
        """Acknowledge only after the caller has advanced its world."""
        if self.pending is None:
            raise RuntimeError("missing before_step")
        done, result, render = self.pending
        sim_time = float(self.engine.sim_time)
        if not np.isfinite(sim_time):
            raise RuntimeError("invalid physics time")
        if self.last_sim_time is not None and sim_time <= self.last_sim_time:
            # A paused GUI must not manufacture samples or successful receipts.
            if done:
                done.put_nowait(dict(error="no physics advance", seq=self.seq))
            self.pending = None
            return
        self.last_sim_time = sim_time
        if frames is None:
            frames = self.engine.frames() if render else {}
        received, wall = time.monotonic(), time.time()
        feedback = self.robot.feedback(*self.engine.sample())
        self.seq += 1
        feedback.update(
            seq=self.seq,
            timestamp=wall,
            received=received,
            world_id=self.world_id,
            sequences={arm: self.seq for arm in ARMS},
            sim_time=sim_time,
        )
        fresh = {}
        if render:
            # Keep the sampling grid. A late render skips elapsed camera slots,
            # never physical steps or FIFO commands.
            elapsed = received - self.next_render
            if elapsed >= self.render_period:
                # Leave room for a physics tick even if a slow render finishes
                # just before a grid boundary (e.g. 100 ms at 30 Hz).
                elapsed += self.period
            self.next_render += (int(elapsed / self.render_period) + 1) * self.render_period
            if hasattr(self.engine, "diagnostics"):
                self.metrics = self.engine.diagnostics()
            for camera, pixels in frames.items():
                if (
                    camera not in CAMERAS
                    or pixels.dtype != np.uint8
                    or pixels.ndim != 3
                    or pixels.shape[2] != 3
                ):
                    raise ValueError("invalid simulation sensor")
                image = np.array(pixels, order="C", copy=True)
                image.flags.writeable = False
                self.frame_counts[camera] += 1
                fresh[camera] = dict(timestamp=wall, received=received, sequence=self.seq, image=image)
        feedback["scene"] = dict(getattr(self, "metrics", {}), frame_counts=self.frame_counts.copy())
        with self.lock:
            self.history.append(feedback)
            self.frames.update(fresh)
        if done:
            done.put_nowait(
                dict(result, seq=self.seq, timestamp_ns=time.time_ns(), monotonic_ns=time.monotonic_ns())
            )
        self.pending = None

    def run(self):
        self.start()
        due = time.monotonic()
        # Allow two camera periods for CPU rendering. Bound both the number
        # of catch-up steps and wall time after a stall, even at low rates.
        recovery = 0.0
        if self.identity["engine"] == "mujoco":
            recovery = min(16 * self.period, 2 * self.render_period, 0.080)
        running = getattr(self.engine, "is_running", None)
        try:
            while not self.stop.is_set() and (running is None or running()):
                self.tick()
                now = time.monotonic()
                due = max(due + self.period, now - recovery)
                if due > now:
                    self.stop.wait(due - now)
        finally:
            self.close()

    def close(self):
        self.stop.set()
        self.listener.close()
        with self.lock:
            for conn in self.connections:
                try:
                    conn.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        self.server.join(1.0)
        self.endpoint.unlink(missing_ok=True)
        self.engine.close()
        if self.server.is_alive() or self.pool.leases:
            raise RuntimeError("simulation session cleanup unconfirmed")
