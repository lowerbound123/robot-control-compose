"""Public export and the source's direct action sequence."""
import importlib.util
from pathlib import Path

import pytest

from rc_policy_sdk.offline import LocalPolicyServices, OfflinePolicySession
from contract_case import build_case
from rc_policy_sdk.testing_direct import ChunkPolicyChecks
from rc_a2_optimized_lift2 import A2OptimizedLift2Policy

ROOT = Path(__file__).resolve().parents[1]


class TestChunkPolicy(ChunkPolicyChecks):
    root = ROOT


def test_main_exports_same_lightweight_class():
    spec = importlib.util.spec_from_file_location('_class_contract_entry', ROOT / 'main.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.Policy is A2OptimizedLift2Policy
    assert not any(name in vars(module) for name in ('initialize', 'policy', 'reset_context', 'release'))
    policy = A2OptimizedLift2Policy()
    assert not hasattr(policy, '_executor')
    policy.close()
    policy.close()


def test_managed_initialization_parses_once_and_preflight_remains_fresh(tmp_path, monkeypatch):
    from rc_a2_optimized_lift2 import policy as implementation

    case = build_case(tmp_path)
    parsed = []
    original = implementation.initial_settings
    def read_settings(*args, **kwargs):
        result = original(*args, **kwargs)
        parsed.append(result)
        return result
    monkeypatch.setattr(implementation, 'initial_settings', read_settings)

    with OfflinePolicySession(case.factory, config=case.config, source_id=ROOT.name, policy_root=ROOT):
        assert len(parsed) == 1

    policy = case.factory()
    binding = LocalPolicyServices(source_id=ROOT.name, instance_id='preflight', policy_root=ROOT)
    try:
        policy.validate_config(case.config, policy_root=ROOT)
        assert len(parsed) == 2
        # A standalone validation cannot pin the checkpoint for a later start.
        (tmp_path / 'weights' / 'stats.json').write_text('{}')
        with pytest.raises(ValueError, match='stats.json'):
            policy.initialize(case.config, services=binding)
    finally:
        policy.close()
        binding.close()
