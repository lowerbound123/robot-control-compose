"""Local worker and image lifetime for runtime control requests."""
import sys

import numpy as np
import pytest
from host_helpers import LocalPolicyProcess as PolicyProcess
from rc_policy_sdk.images import ImagePool


@pytest.fixture
def local_worker(tmp_path):
    pool = ImagePool(tmp_path / "frames", cameras=("head",))
    pool.publish("head", np.zeros((2, 3, 3), np.uint8), 1.)
    lease = pool.acquire()
    workers = []

    def create(source, mode="qpos", commands=None):
        directory = tmp_path / f"policy-{len(workers)}"
        directory.mkdir()
        (directory / "main.py").write_text(source)
        (directory / "main.py").with_name("compose.yaml").write_text("services:\n  policy:\n    image: fixture:local\n")
        worker = PolicyProcess(directory, {"id": "pause-demo",
                               "execution": {"control_mode": mode}, "tui_commands": commands or {}},
                               python_command=[sys.executable], init_timeout_s=3,
                               inference_timeout_s=3, release_timeout_s=1)
        workers.append(worker)
        request = {"request_id": 1, "generation": 7, "config_version": 1,
                   "state": {"qpos": [1.] * 14, "eef": [2.] * 14},
                   "action_chunk": {"actions": [], "modes": []} if mode == "mixed" else [],
                   "images": lease.descriptors}
        return worker, request

    yield create
    for worker in reversed(workers):
        worker.close()
    lease.release()
    pool.close()
