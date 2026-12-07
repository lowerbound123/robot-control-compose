"""A real worker policy recording observable cross-process lifecycle events."""

import json
import os
from pathlib import Path
import subprocess
import sys
import time

import numpy as np


from rc_policy_sdk import BasePolicy, PolicyCapabilities


class Policy(BasePolicy):
    capabilities = PolicyCapabilities(configure=True)


    def record(self, kind, **fields):
        event = {"kind": kind, "id": self.policy_config["id"], "pid": os.getpid(),
                 "time_ns": time.monotonic_ns(), **fields}
        with Path(self.policy_config["params"]["events_path"]).open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(event) + "\n")


    def configure(self, candidate, key, value, callback):
        parts = key.split('.')
        node = candidate
        for part in parts[:-1]:
            node = node[part]
        if parts[-1] not in node:
            raise ValueError("unknown config field")
        node[parts[-1]] = json.loads(value)
        if key == "execution.call_every_actions":
            callback("reinitialize")


    def initialize(self, config, *, services):
        super().initialize(config, services=services)
        self.resets = 0
        self.record("initialize_start")
        if config["params"]["spawn_child"]:
            child = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(60)"],
                start_new_session=config["params"]["detached_child"],
            )
            self.record("child", child_pid=child.pid)
        time.sleep(config["params"]["initialize_delay_s"])
        self.record("initialize_done")



    def step(self, state, action_chunk, images, *, call):
        config = self.policy_config
        self.record("inference_start", value=self.policy_config["params"]["value"],
               same_config=self.policy_config is config,
               readonly=all(not image.flags.writeable for image in images.values()),
               cameras=sorted(images), remaining=len(action_chunk), qpos=state["qpos"])
        time.sleep(config["params"]["delay_s"])
        if config["params"].get("raise_inference"):
            raise RuntimeError("old policy inference failed during switch")
        actions = np.full((config["params"]["chunk_size"], 14),
                          self.policy_config["params"]["value"], dtype=np.float64)
        self.record("inference_done")
        return self.make_result(actions)


    def reset(self):
        self.resets += 1
        self.record("reset_context", count=self.resets)


    def close(self):
        self.record("release_start")
        time.sleep(self.policy_config["params"]["release_delay_s"])
        self.record("release_done")
