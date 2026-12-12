"""Public export and the source's direct action sequence."""
import importlib.util
from pathlib import Path

from rc_policy_sdk.testing_direct import ChunkPolicyChecks
from rc_pi05_lift2 import Pi05Lift2Policy

ROOT = Path(__file__).resolve().parents[1]


class TestChunkPolicy(ChunkPolicyChecks):
    root = ROOT


def test_main_exports_same_lightweight_class():
    spec = importlib.util.spec_from_file_location('_class_contract_entry', ROOT / 'main.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.Policy is Pi05Lift2Policy
    assert not any(name in vars(module) for name in ('initialize', 'policy', 'reset_context', 'release'))
    policy = Pi05Lift2Policy()
    assert not hasattr(policy, '_executor')
    policy.close()
    policy.close()
