"""The installed public class runs with NumPy frames and local services only."""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import copy

import numpy as np

from rc_policy_sdk import BasePolicy, PolicyCall, PolicyImages, PolicyResult
from rc_policy_sdk.offline import LocalPolicyServices

ROOT = Path(__file__).resolve().parents[1]


def build(tmp_path):
    spec = spec_from_file_location('_direct_case_' + ROOT.name, ROOT / 'tests' / 'contract_case.py')
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.build_case(tmp_path)


def call(services, consumed=0):
    return PolicyCall(observation_id=f'frame-{consumed}', consumed_actions=consumed,
                      control_epoch=1, config_version=1, context_id=services.identity.context_id)


def test_public_class_direct_numpy_call_outside_source(tmp_path, monkeypatch):
    case = build(tmp_path)
    config = copy.deepcopy(case.config)
    policy = case.factory()
    assert isinstance(policy, BasePolicy)
    assert policy.API_VERSION == 2
    services = LocalPolicyServices(source_id=ROOT.name, instance_id=config['id'], policy_root=ROOT)
    # A source asset path must come from services, never the current working directory.
    monkeypatch.chdir(tmp_path)
    arrays = {name: np.array(frame, copy=True) for name, frame in case.images.items()}
    images = PolicyImages.from_arrays(arrays, timestamps={name: 1.25 for name in arrays})
    originals = {name: frame.copy() for name, frame in images.items()}
    try:
        policy.validate_config(config, policy_root=ROOT)
        assert policy.initialize(config, services=services) is None
        assert policy.policy_config is config and policy.services is services
        result = policy.step(case.state, case.action_chunk, images, call=call(services))
        assert isinstance(result, PolicyResult) and result.control is None
        assert not result.chunk.actions.flags.writeable
        case.expected_result(result)
        if policy.capabilities.monitor:
            snapshot = policy.monitor()
            assert isinstance(snapshot, dict)
            assert all(isinstance(key, str) and type(value) in (str, int, float, bool)
                       for key, value in snapshot.items())
        if policy.capabilities.observe and policy.wants_observations():
            assert policy.observe(case.state, images, call=call(services)) is None
        if policy.capabilities.configure:
            candidate, effects = copy.deepcopy(config), []
            policy.configure(candidate, 'execution.call_every_actions', '2', effects.append)
            assert candidate['execution']['call_every_actions'] == 2
            assert config == case.config and effects == []
        for name in images:
            assert not images[name].flags.writeable
            np.testing.assert_array_equal(images[name], originals[name])
        policy.reset()
        if policy.capabilities.resume:
            policy.resume()
    finally:
        try:
            policy.close()
            policy.close()
        finally:
            services.close()
    if case.after_release:
        case.after_release()


def test_two_direct_instances_have_independent_resources(tmp_path):
    cases, policies, bindings = [], [], []
    try:
        for i in range(2):
            directory = tmp_path / str(i)
            directory.mkdir()
            case = build(directory)
            services = LocalPolicyServices(source_id=ROOT.name, instance_id=f'{ROOT.name}-{i}', policy_root=ROOT)
            policy = case.factory()
            cases.append(case)
            policies.append(policy)
            bindings.append(services)
            policy.initialize(copy.deepcopy(case.config), services=services)
        assert policies[0] is not policies[1]
        assert policies[0].policy_config is not policies[1].policy_config
        policies[0].close()
        bindings[0].close()
        result = policies[1].step(cases[1].state, cases[1].action_chunk, cases[1].images, call=call(bindings[1]))
        cases[1].expected_result(result)
    finally:
        for policy in policies:
            policy.close()
        for services in bindings:
            services.close()


def test_initialize_failure_closes_resources_and_revokes_binding(tmp_path):
    import pytest
    from rc_policy_sdk.offline import OfflinePolicySession
    case = build(tmp_path)
    template = case.factory()
    injected = {}
    for parameter, field in [('backend_factory', '_backend_factory'), ('session_factory', '_session_factory'),
                             ('provider_factory', '_provider_factory'), ('provider_settings', '_settings_override')]:
        if hasattr(template, field):
            injected[parameter] = getattr(template, field)
    bindings = []

    class InitializationFails(type(template)):
        def initialize(self, config, *, services):
            super().initialize(config, services=services)
            bindings.append(services)
            raise RuntimeError('injected initialization failure after resources were acquired')

    with pytest.raises(RuntimeError, match='injected initialization failure'):
        OfflinePolicySession(lambda: InitializationFails(**injected), config=case.config,
                             source_id=ROOT.name, policy_root=ROOT)
    if case.after_release:
        case.after_release()
    assert len(bindings) == 1
    with pytest.raises(RuntimeError, match='closed'):
        bindings[0].globals.snapshot()


def test_close_before_initialize_is_terminal(tmp_path):
    import pytest
    case = build(tmp_path)
    policy = case.factory()
    services = LocalPolicyServices(source_id=ROOT.name, instance_id=case.config['id'], policy_root=ROOT)
    policy.close()
    policy.close()
    try:
        with pytest.raises(RuntimeError, match='initialized once'):
            policy.initialize(case.config, services=services)
    finally:
        services.close()


"""Background diagnostics use a revocable context service; only step returns control."""
import threading
import numpy as np
import pytest

from rc_policy_sdk import FinishRequest, PolicyCall
from rc_policy_sdk.offline import LocalPolicyServices



def test_background_completion_uses_live_binding_and_step_returns_finish(tmp_path):
    case = build(tmp_path)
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


def test_cached_chunk_preserves_clipping_annotations(tmp_path):
    from rc_policy_sdk import ActionChunk
    case = build(tmp_path)
    policy = case.factory()
    services = LocalPolicyServices(source_id=ROOT.name, instance_id=case.config['id'], policy_root=ROOT)
    try:
        policy.initialize(case.config, services=services)
        first = policy.step(case.state, case.action_chunk, case.images, call=call(services))
        clipped = np.zeros(first.chunk.actions.shape, dtype=bool)
        clipped[0, 0] = True
        marked = ActionChunk(first.chunk.actions, first.chunk.modes, clipped=clipped)
        result = policy.step(case.state, marked, case.images, call=call(services))
        np.testing.assert_array_equal(result.chunk.actions, first.chunk.actions)
        np.testing.assert_array_equal(result.chunk.clipped, clipped)
    finally:
        try:
            policy.close()
        finally:
            services.close()
