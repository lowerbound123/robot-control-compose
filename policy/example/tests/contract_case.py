from rc_policy_sdk.testing import expect_joints
from pathlib import Path

from rc_policy_sdk.testing import PolicyContractCase, example_config, load_entry

ROOT = Path(__file__).resolve().parents[1]


def build_case(tmp_path):
    entry = load_entry(ROOT, sources=('src',))
    config = example_config(ROOT)
    config['params'].update(table_logs=False, reader_url='', chunk_size=2)
    return PolicyContractCase(entry, config, expect_joints(2))
