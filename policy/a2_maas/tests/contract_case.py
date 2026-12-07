from rc_policy_sdk.testing import expect_joints
from unittest.mock import patch
import numpy as np
from pathlib import Path

from rc_policy_sdk.testing import PolicyContractCase, example_config, load_entry

ROOT = Path(__file__).resolve().parents[1]


class Session:
    slot_count = 32
    slot_stride = 15
    generation = 1
    seq = 0
    closed = False

    def predict(self, request, deadline):
        self.seq += 1
        return np.tile(request['qpos'], (50, 1)).astype('float32'), {}

    def lifecycle(self, op, deadline):
        self.generation += 1

    def close(self):
        self.closed = True

    def verify_closed(self):
        assert self.closed


def build_case(tmp_path):
    entry = load_entry(ROOT, sources=('src',))
    config = example_config(ROOT)
    backend = Session()
    adapter = patch('rc_a2_maas.runtime.Session', return_value=backend)
    return PolicyContractCase(entry, config, expect_joints(50, grippers=(0.04, 0.04)), backend=adapter, after_release=backend.verify_closed)
