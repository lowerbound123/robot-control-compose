"""Source-owned class contracts, runnable with the installed SDK."""
from pathlib import Path

import threading
import numpy as np
import pytest

from rc_policy_sdk import FinishRequest, PolicyCall
from rc_policy_sdk.offline import LocalPolicyServices
from rc_policy_sdk.testing_direct import DirectPolicyChecks

ROOT = Path(__file__).resolve().parents[1]


class TestDirectPolicy(DirectPolicyChecks):
    root = ROOT


def test_background_completion_uses_live_binding_and_step_returns_finish(tmp_path):
    from rc_policy_sdk.testing import load_case
    case = load_case(ROOT, tmp_path)[1]
    case.config['params']['check_every_steps'] = 1
    gate, started = threading.Event(), threading.Event()

    class Provider:
        closed = False
        def decide(self, snapshots):
            started.set()
            assert gate.wait(3)
            return True
        def close(self):
            self.closed = True

    provider = Provider()
    policy = type(case.factory())(provider_factory=lambda settings, **kwargs: provider)
    services = LocalPolicyServices(source_id=ROOT.name, instance_id=case.config['id'], policy_root=ROOT)
    def tick(count, version=1):
        return PolicyCall(observation_id=f'observation-{count}', consumed_actions=count,
                          control_epoch=1, config_version=version, context_id=services.identity.context_id)
    try:
        policy.initialize(case.config, services=services)
        first_call = tick(0)
        first = policy.step(case.state, case.action_chunk, case.images, call=first_call)
        second = policy.step(case.state, first.chunk, case.images, call=tick(1))
        assert first.control is second.control is None
        assert started.wait(3)
        # An accepted normal config version changes the event envelope; request provenance stays fixed.
        services.config_version = 2
        gate.set()
        policy.pending.result(timeout=3)
        completed = [r for r in services.events.records if r['document']['event'] == 'llm_failure.request.completed']
        assert len(completed) == 1
        record = completed[0]
        assert record['config_version'] == 2
        assert record['context_id'] == first_call.context_id
        assert record['document']['payload']['source_config_version'] == 1
        assert record['document']['payload']['source_observation_id'] == 'observation-1'
        assert first_call.observation_id == 'observation-0' and first_call.consumed_actions == 0
        result = policy.step(case.state, second.chunk, case.images, call=tick(1, 2))
        assert isinstance(result.control, FinishRequest)
        assert result.control.outcome == 'terminated'
        np.testing.assert_array_equal(result.chunk.actions, first.chunk.actions)
        retained_emit = services.events.emit
    finally:
        gate.set()
        try:
            policy.close()
        finally:
            services.close()
    assert provider.closed
    from rc_policy_sdk.events import PolicyEvent
    with pytest.raises(RuntimeError, match='closed'):
        retained_emit(PolicyEvent(1, 'llm_failure', 'late', 'late-query', 'info', {}))
