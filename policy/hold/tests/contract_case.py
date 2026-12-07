from rc_policy_sdk.testing import expect_joints
from pathlib import Path

from rc_policy_sdk.testing import PolicyContractCase, example_config, load_entry

ROOT = Path(__file__).resolve().parents[1]


def build_case(tmp_path):
    entry = load_entry(ROOT, sources=('src',))
    config = example_config(ROOT)
    config['params']['chunk_size'] = 3
    return PolicyContractCase(entry, config, expect_joints(3))
