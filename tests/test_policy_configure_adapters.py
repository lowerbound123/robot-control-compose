"""Policy-owned parsing and lifecycle selection, without loading model backends."""
import copy
from contextlib import ExitStack
from importlib import import_module
from pathlib import Path

import pytest

from rc_policy_sdk.offline import OfflinePolicySession
from rc_policy_sdk.testing import load_case

ROOT = Path(__file__).resolve().parents[1]
SOURCES = ('example', 'hold', 'llm_direction', 'llm_failure', 'pi05',
           'qwen35_single', 'qwen35_twostage', 'internvla_maas')


@pytest.fixture
def entry(tmp_path, monkeypatch):
    # load_case adds bundle import roots. Restore sys.path after each case.
    import sys
    monkeypatch.setattr(sys, 'path', sys.path.copy())
    with ExitStack() as stack:
        def load(source):
            root = ROOT / 'policy' / source
            bundle, case = load_case(root, tmp_path)
            stack.enter_context(case.backend)
            session = stack.enter_context(OfflinePolicySession(
                case.factory, config=case.config, source_id=bundle.source_id,
                policy_root=case.policy_root or root))
            return session
        yield load


@pytest.mark.parametrize('source', SOURCES)
def test_every_source_owns_its_configure_handler(entry, source):
    policy = entry(source).policy
    assert policy.capabilities.configure and callable(policy.configure), source


@pytest.mark.parametrize('source,key,raw,expected,effect', [
    ('example', 'params.message', '"带有 \\"引号\\" 的消息"', '带有 "引号" 的消息', None),
    ('example', 'params.message', 'plain text with spaces', 'plain text with spaces', None),
    ('example', 'params.message', "'single quoted text'", 'single quoted text', None),
    ('example', 'params.log_every_n_calls', '7', 7, None),
    ('example', 'params.inference_delay_s', '0.25', .25, None),
    ('example', 'params.reset_token', '1', 1, 'reset'),
    ('example', 'params.chunk_size', '3', 3, 'reinitialize'),
    ('example', 'params.reader_url', '"http://reader:8080"', 'http://reader:8080', 'reinitialize'),
    ('hold', 'params.chunk_size', '12', 12, None),
    ('llm_direction', 'params.task', 'move another cup', 'move another cup', 'reinitialize'),
    ('llm_direction', 'params.translation_m', '0.02', .02, 'reinitialize'),
    ('llm_failure', 'params.history_size', '8', 8, 'reinitialize'),
    ('qwen35_single', 'params.task', '"move cup"', 'move cup', 'reset'),
    ('qwen35_twostage', 'params.task', 'null', None, 'reset'),
    ('example', 'execution.mode', 'async', 'async', None),
    ('hold', 'execution.call_every_actions', '3', 3, None),
    ('internvla_maas', 'execution.mode', 'sync', 'sync', None),
    ('llm_failure', 'execution.control_mode', 'mixed', 'mixed', 'reinitialize'),
    ('example', 'execution.control_mode', 'epos', 'epos', 'reinitialize'),
])
def test_configuration_edits_only_candidate_and_selects_effect(entry, source, key, raw, expected, effect):
    session = entry(source)
    active = session.config
    before = copy.deepcopy(active)
    candidate = copy.deepcopy(active)
    policy = session.policy
    context_id = session.services.identity.context_id
    effects = []
    assert policy.configure(candidate, key, raw, effects.append) is None
    section, leaf = key.split('.')
    assert candidate[section][leaf] == expected
    assert effects == ([] if effect is None else [effect])
    assert active == before
    assert session.policy is policy and policy.policy_config is active
    assert session.services.identity.context_id == context_id and session.config_version == 1


@pytest.mark.parametrize('source', SOURCES)
def test_command_worker_configuration_requires_reinitialize(entry, source):
    session = entry(source)
    config = copy.deepcopy(session.config)
    effects = []
    session.policy.configure(config, 'execution.tui_command_workers', '3', effects.append)
    assert config['execution']['tui_command_workers'] == 3
    assert effects == ['reinitialize']


@pytest.mark.parametrize('source,key,raw', [
    *[(source, 'id', 'other') for source in SOURCES],
    *[(source, 'params.unknown', '1') for source in SOURCES],
    *[(source, 'execution.tui_command_workers', 'true') for source in SOURCES],
    ('example', 'params.chunk_size', '0'),
    ('example', 'params.chunk_size', 'true'),
    ('example', 'params.message', '{"nested": [1, 2]}'),
    ('example', 'params.message', '"unterminated'),
    ('example', 'params.reset_token', '-1'),
    ('example', 'params.inference_delay_s', 'NaN'),
    ('hold', 'params.chunk_size', '-1'),
    ('hold', 'execution.control_mode', 'epos'),
    ('llm_direction', 'params.task', '""'),
    ('llm_direction', 'params.chunk_size', '0'),
    ('llm_direction', 'params.request_when_remaining', '30'),
    ('llm_direction', 'execution.control_mode', 'qpos'),
    ('llm_failure', 'params.history_size', '1'),
    ('llm_failure', 'params.task', 'unsupported'),
    ('internvla_maas', 'execution.control_mode', 'epos'),
])
def test_rejected_configuration_changes_nothing(entry, source, key, raw):
    session = entry(source)
    candidate = copy.deepcopy(session.config)
    before = copy.deepcopy(candidate)
    effects = []
    with pytest.raises(ValueError):
        session.policy.configure(candidate, key, raw, effects.append)
    assert candidate == before
    assert session.config == before and session.config_version == 1
    assert effects == []


@pytest.mark.parametrize('source', ('pi05', 'qwen35_single', 'qwen35_twostage',
                                     'internvla_maas'))
def test_model_file_is_validated_without_calling_live_context(entry, source, monkeypatch):
    session = entry(source)
    candidate = copy.deepcopy(session.config)
    calls = []
    implementation = type(session.policy).__module__
    if source == 'internvla_maas':
        implementation = implementation.rsplit('.', 1)[0] + '.configuration'
    monkeypatch.setattr(import_module(implementation), 'load_model_config', lambda path, **kwargs: calls.append((path, kwargs)))
    effects = []
    session.policy.configure(candidate, 'params.model_config_path', '"new model.json"', effects.append)
    assert candidate['params']['model_config_path'] == 'new model.json'
    assert effects == ['reinitialize']
    assert len(calls) == 1 and calls[0][0] == 'new model.json'
    assert calls[0][1]['project_root'] == session.services.policy_root
    if source in ('qwen35_single', 'qwen35_twostage'):
        assert calls[0][1]['workflow'] == ('single' if source == 'qwen35_single' else 'two_stage')


@pytest.mark.parametrize('source', ('pi05', 'qwen35_single', 'qwen35_twostage',
                                     'internvla_maas', 'llm_direction', 'llm_failure'))
def test_missing_model_or_provider_is_rejected_before_candidate_changes(entry, source, tmp_path):
    session = entry(source)
    candidate = copy.deepcopy(session.config)
    before = copy.deepcopy(candidate)
    effects = []
    leaf = 'provider_config_path' if source.startswith('llm_') else 'model_config_path'
    with pytest.raises((ValueError, FileNotFoundError)):
        session.policy.configure(candidate, 'params.' + leaf, str(tmp_path / 'missing'), effects.append)
    assert candidate == before
    assert session.config == before and session.config_version == 1
    assert effects == []


def test_example_reset_token_has_a_meaningful_context_reset(entry):
    session = entry('example')
    policy = session.policy
    policy.stats['calls'] = 4
    policy.pending_result = ('completed', 'stale task')
    candidate = copy.deepcopy(session.config)
    effects = []
    policy.configure(candidate, 'params.reset_token', '1', effects.append)
    assert policy.stats['calls'] == 4
    assert policy.pending_result == ('completed', 'stale task')
    assert effects == ['reset']
    session.configure('params.reset_token', '1')
    assert session.policy is policy and session.config_version == 2 and session.paused
    assert policy.stats['calls'] == 0
    assert policy.pending_result is None
    session.configure('params.chunk_size', '7')
    assert session.policy is not policy and session.config_version == 3 and session.paused
    assert session.policy.policy_config['params']['chunk_size'] == 7


@pytest.mark.parametrize('source', (*SOURCES, 'pi05_lift2', 'openwam_maas_acone', 'openwam_maas_lift2'))
def test_connector_switch_action_is_retired(entry, source):
    session = entry(source)
    config = copy.deepcopy(session.config)
    before = copy.deepcopy(config)
    effects = []
    with pytest.raises(ValueError):
        session.policy.configure(config, 'execution.on_connector_switch', 'reinitialize_policy', effects.append)
    assert config == before and effects == []


@pytest.mark.parametrize('source', SOURCES)
@pytest.mark.parametrize('mode', ['sync', 'async'])
def test_rc_owns_mode_and_call_cadence_for_every_policy(entry, source, mode):
    from rc_policy_sdk.catalog import validate_policy
    from rc_policy_sdk.configuration import validate_candidate
    session = entry(source)
    active = session.config
    candidate, effects = copy.deepcopy(active), []
    session.policy.configure(candidate, 'execution.mode', mode, effects.append)
    session.policy.configure(candidate, 'execution.call_every_actions', '7', effects.append)
    validate_candidate(active, candidate, None)
    validate_policy(candidate)
    session.policy.validate_config(candidate, policy_root=session.services.policy_root)
    assert candidate['execution']['mode'] == mode
    assert candidate['execution']['call_every_actions'] == 7
    assert not effects


def test_shared_sdk_still_rejects_unknown_execution_mode(entry):
    from rc_policy_sdk.configuration import validate_candidate
    session = entry('example')
    active = session.config
    candidate = copy.deepcopy(active)
    session.policy.configure(candidate, 'execution.mode', 'unknown', lambda _: None)
    with pytest.raises(ValueError, match='mode'):
        validate_candidate(active, candidate, None)
