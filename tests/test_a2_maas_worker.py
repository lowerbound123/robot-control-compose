"""Exercise the shipped policy through the SDK host, shared images and RC buffer."""
import json
import os
import subprocess
import sys
import threading
from contextlib import ExitStack, contextmanager
from pathlib import Path

import numpy as np
import pytest
from config_helpers import read_config
from host_helpers import LocalPolicyProcess
from project_templates import copy_templates
from rc_policy_sdk.images import ImagePool
from worker_helpers import wait

ROOT = Path(__file__).resolve().parents[1]

msgpack = pytest.importorskip("msgpack")
server = pytest.importorskip("websockets.sync.server")
CAMERAS = ("head", "left_wrist", "right_wrist")


def policy_directory(root, url, **params):
    directory = copy_templates(ROOT / "policy/a2_maas", root / "a2_maas")
    manifest = read_config(directory / "policy.yaml")
    manifest["params"].update(service_url=url, task="separate the cables", **params)
    (directory / "policy.yaml").write_text(json.dumps(manifest))
    return directory, manifest


@pytest.fixture
def portable_server(tmp_path):
    # CI can check the repository alone. Set the variable to require the
    # separate deliverable or a detached copy of it for the integration run.
    location = os.environ.get("A2_MAAS_SERVICE_ROOT")
    root = Path(location) if location else ROOT.parent / "a2_maas"
    if not (root / "tests/fake_server.py").is_file():
        if location:
            pytest.fail(f"A2_MAAS_SERVICE_ROOT lacks tests/fake_server.py: {root}")
        pytest.skip("standalone A2 service is not installed beside this checkout")
    ready = tmp_path / "port"
    log = tmp_path / "service.log"
    # The server must boot with system dependencies and its own directory.
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        p for p in env.get("PYTHONPATH", "").split(os.pathsep)
        if p and not Path(p).resolve().is_relative_to(ROOT)
    )
    with log.open("w") as output, subprocess.Popen(
        [sys.executable, "-m", "tests.fake_server", "--host", "127.0.0.1",
         "--port", "0", "--ready-file", str(ready)],
        cwd=root, env=env, stdout=output, stderr=subprocess.STDOUT,
    ) as service:
        try:
            wait(lambda: (ready.exists() and ready.read_text().strip()) or service.poll() is not None)
            assert service.poll() is None, log.read_text()
            yield f"ws://127.0.0.1:{int(ready.read_text())}/v1/a2"
        finally:
            service.terminate()
            try:
                service.wait(timeout=5)
            except subprocess.TimeoutExpired:
                service.kill()
                service.wait()


def test_two_workers_share_server_and_reset_only_one_session(tmp_path, portable_server):
    pool = ImagePool(tmp_path / "frames", cameras=CAMERAS)
    for name in CAMERAS:
        pool.publish(name, np.full((8, 12, 3), 94, np.uint8), 1.)
    qpos = np.zeros(14, dtype=np.float32)
    qpos[6], qpos[13] = -1.25, 1.5

    with ExitStack() as stack:
        stack.callback(pool.close)
        workers = {}
        for ordinal, robot_type in enumerate(("arx_acone", "arx_lift2")):
            directory, manifest = policy_directory(tmp_path / robot_type, portable_server, robot_type=robot_type)
            manifest["id"] = f"a2_maas-{ordinal}"
            worker = LocalPolicyProcess(directory, manifest, init_timeout_s=10, inference_timeout_s=4, release_timeout_s=2)
            stack.callback(worker.close)
            worker.start()
            workers[robot_type] = worker

        def predict(robot_type, request_id, value, grippers):
            worker = workers[robot_type]
            lease = pool.acquire()
            try:
                worker.submit(dict(request_id=request_id, generation=1, config_version=1,
                                   state={"qpos": qpos.tolist()}, action_chunk=[], images=lease.descriptors,
                                   runtime={"control_epoch": 1, "consumed_actions": request_id}))
                reply = wait(worker.poll, timeout=5)
                assert reply["type"] == "result" and reply["images_released"], reply
                actions = np.array(reply["actions"])
                assert actions.shape == (50, 14)
                np.testing.assert_allclose(actions[:, 0], value)
                np.testing.assert_allclose(actions[:, [6, 13]], np.tile(grippers, (50, 1)))
            except BaseException:
                worker.close()
                assert worker.cleanup_confirmed
                raise
            finally:
                lease.release()

        predict("arx_acone", 1, 1, [.04, .04])
        predict("arx_lift2", 1, 2, [0., 4.9])
        workers["arx_acone"].reset_context()
        predict("arx_acone", 2, 1, [.04, .04])
        workers["arx_lift2"].resume_context()
        predict("arx_lift2", 2, 3, [0., 4.9])
        assert not workers["arx_acone"].close()
        assert workers["arx_acone"].cleanup_confirmed
        predict("arx_lift2", 3, 4, [4.9, 4.9])


@contextmanager
def held_prediction():
    """Mark action blocks so the RC test can identify the replacement seam."""
    pending, release = threading.Event(), threading.Event()

    def handle(socket):
        hello = msgpack.unpackb(socket.recv(), raw=False)
        def send(value):
            socket.send(msgpack.packb(value, use_bin_type=True))
        send({**hello, "type": "ready", "generation": 0, "action_space": "absolute_qpos",
              "chunk_size": 50, "action_dim": 14, "history_slot_count": 2, "history_slot_stride": 2})
        blocks = 0
        for raw in socket:
            request = msgpack.unpackb(raw, raw=False)
            ids = {key: request[key] for key in ("generation", "seq")}
            if request["type"] in ("reset", "resume"):
                send({**ids, "type": "ack", "op": request["type"]})
                continue
            assert request["type"] == "predict"
            blocks += 1
            if blocks == 2:
                pending.set()
                assert release.wait(6), "RC test did not release the second block"
            actions = np.zeros((50, 14), dtype="<f4")
            actions[:, 0] = blocks / 8
            actions[:, 1] = np.arange(50) / 128
            send({**ids, "type": "actions", "actions": actions.tobytes(),
                  "monitor": {"server_inference_ms": 1., "subtask": "", "language_refresh_pending": 0,
                              "language_refresh_completed": 0, "language_refresh_error": ""}})

    with server.serve(handle, "127.0.0.1", 0) as listener:
        thread = threading.Thread(target=listener.serve_forever)
        thread.start()
        try:
            yield f"ws://127.0.0.1:{listener.socket.getsockname()[1]}/v1/a2", pending, release
        finally:
            release.set()
            listener.shutdown()
            thread.join(timeout=5)


def test_async_worker_fuses_against_remaining_actions_at_reply(tmp_path, monkeypatch):
    from robot_control.controller import RobotController
    from camera_robot_helpers import ThreeCameraRobot, completed

    with held_prediction() as (url, pending, release):
        directory, manifest = policy_directory(tmp_path / "policy", url, pipelined=True, trunk_mode="tail")
        manifest["execution"]["mode"] = "async"
        (directory / "policy.yaml").write_text(json.dumps(manifest))
        rc = read_config(ROOT / "configs/rc.mock.yaml.example")
        rc.update(policy_directory=str(directory.parent), startup_policy=directory.name,
                  outputs_directory=str(tmp_path / "outputs"), frequency_hz=30)
        rc["safety"]["enabled"] = False
        path = tmp_path / "rc.yaml"
        path.write_text(json.dumps(rc))
        controller = RobotController(path, robot=ThreeCameraRobot(), process_factory=LocalPolicyProcess)
        accept = controller.buffer.accept
        splices = []

        def capture(request, chunk, **kwargs):
            before = controller.buffer.current()
            accepted = accept(request, chunk, **kwargs)
            if chunk.transition is not None:
                splices.append((before, controller.buffer.current(), controller.buffer.last_trim, chunk, accepted))
            return accepted

        monkeypatch.setattr(controller.buffer, "accept", capture)
        controller.start()
        try:
            wait(lambda: controller.status()["state"] == "paused" and controller._worker is not None)
            assert completed(controller, "resume")["status"] == "succeeded"
            assert pending.wait(5)
            consumed = controller.status()["consumed"]
            wait(lambda: controller.status()["consumed"] >= consumed + 3, timeout=3)
            release.set()
            wait(lambda: splices, timeout=4)
            before, after, trimmed, chunk, accepted = splices[0]
            assert accepted and trimmed >= 3
            assert chunk.transition.trunk_mode == "tail"
            assert before[0] == .125 and (chunk.actions[:, 0] == .25).all()
            np.testing.assert_array_equal(after, before)
            assert completed(controller, "pause")["status"] == "succeeded"
            for command in ("policy a2_maas config set params.robot_type arx_lift2",
                            "policy a2_maas switch-task 'sort cables'",
                            "policy a2_maas config save"):
                receipt = completed(controller, command)
                assert receipt["status"] == "succeeded", receipt
            saved = read_config(directory / "policy.yaml")["params"]
            assert (saved["robot_type"], saved["task"], saved["service_url"]) == ("arx_lift2", "sort cables", url)
        finally:
            release.set()
            controller.submit("exit")
            assert controller.done.wait(15), controller.read_events()
