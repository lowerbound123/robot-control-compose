from pathlib import Path

from rc_policy_sdk.testing import run_contract


def test_policy_callbacks(tmp_path):
    run_contract(Path(__file__).resolve().parents[1], tmp_path)
