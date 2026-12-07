from rc_policy_sdk.testing import FixedActionBackend, expect_joints
from unittest.mock import patch
from pathlib import Path

from rc_policy_sdk.testing import PolicyContractCase, example_config, load_entry

ROOT = Path(__file__).resolve().parents[1]


def build_case(tmp_path):
    entry = load_entry(ROOT, sources=('src',))
    config = example_config(ROOT)
    backend = FixedActionBackend(32)
    backend.last_request_bytes = 0
    backend.server_latency_ms = 0.
    adapter = patch('rc_openwam_maas_acone.backend.OpenWAMBackend', return_value=backend)
    return PolicyContractCase(entry, config, expect_joints(32, grippers=(0.04, 0.04)), backend=adapter, after_release=backend.verify_closed,
                              inject_timeout=backend.inject_timeout)
