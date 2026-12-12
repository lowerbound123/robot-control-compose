"""Targeted review regressions for shared class-v2/offline contracts."""
import copy

import numpy as np
import pytest

from rc_policy_sdk import BasePolicy, PolicyChain, PolicyImages, Table, TableOutput
from rc_policy_sdk.offline import LocalPolicyServices, OfflinePolicySession


def config():
    return {'schema_version': 3, 'id': 'review', 'params': {'value': 1},
            'execution': {'mode': 'sync', 'control_mode': 'qpos', 'call_every_actions': 1},
            'hot_reloadable': ['params.value']}


class Minimal(BasePolicy):
    def step(self, state, action_chunk, images, *, call):
        return self.make_result([[0] * 14])


def test_table_wrapped_command_applies_its_business_patch(tmp_path):
    class Policy(Minimal):
        def change(self):
            return TableOutput(result={'params.value': 2}, tables=[Table(columns=['value'], rows=[[2]])])
    cfg = config()
    cfg['tui_commands'] = {'change': {'handler': 'change', 'args': [], 'effect': 'update_config'}}
    with OfflinePolicySession(Policy, config=cfg, source_id='review', policy_root=tmp_path) as session:
        session.command('change')
        assert session.config['params']['value'] == 2 and session.config_version == 2


@pytest.mark.parametrize('value', [float('nan'), object(), {1: 'one', '1': 'other'}])
def test_offline_commands_validate_the_same_json_result_contract(tmp_path, value):
    class Policy(Minimal):
        def custom(self): return value
    cfg = config()
    cfg['tui_commands'] = {'custom': {'handler': 'custom', 'args': []}}
    with OfflinePolicySession(Policy, config=cfg, source_id='review', policy_root=tmp_path) as session:
        with pytest.raises((TypeError, ValueError)):
            session.command('custom')


def test_managed_chain_keeps_each_actual_startup_preflight_separate(tmp_path):
    prepared = []
    actual = []

    class Child(Minimal):
        def validate_config(self, candidate, *, policy_root):
            prepared.append(self)
            if self.get_initialization_cache() is not None:
                self.get_initialization_cache()['owner'] = self

        def initialize(self, config, *, services):
            assert self.get_initialization_cache()['owner'] is self
            actual.append(self)
            super().initialize(config, services=services)

    with OfflinePolicySession(lambda: PolicyChain([Child, Child]), config=config(),
                              source_id='review', policy_root=tmp_path):
        assert len(prepared) == len(set(prepared)) == 4
        assert actual == prepared[-2:]
        assert all(policy.get_initialization_cache() is None for policy in prepared)


def test_chain_validates_all_actual_instances_before_initializing_any(tmp_path):
    constructed, validated, initialized = [], [], []
    class Child(Minimal):
        def __init__(self): constructed.append(self)
        def validate_config(self, candidate, *, policy_root): validated.append(self)
        def initialize(self, config, *, services):
            assert self in validated, 'unvalidated factory result initialized'
            assert all(child in validated for child in constructed), 'not all stages validated before initialize'
            super().initialize(config, services=services)
            initialized.append(self)
    services = LocalPolicyServices(source_id='review', instance_id='review', policy_root=tmp_path)
    chain = PolicyChain([Child, Child])
    try:
        chain.validate_config(copy.deepcopy(config()), policy_root=tmp_path)
        chain.initialize(config(), services=services)
        assert len(initialized) == 2 and initialized[0] is not initialized[1]
        assert all(child in validated for child in initialized)
    finally:
        chain.close()
        services.close()


@pytest.mark.parametrize('dtype', ['U1', 'S1', 'complex64', 'datetime64[ns]', 'object'])
def test_array_images_reject_nonimage_dtypes(dtype):
    with pytest.raises((TypeError, ValueError)):
        PolicyImages.from_arrays({'head': np.zeros((2, 2), dtype=dtype)}, timestamps={'head': 0.})


def test_injected_lease_service_is_revoked_with_its_local_context(tmp_path):
    class Leases:
        supported = True
        def register_remote(self, *args, **kwargs): return 'registered'
    services = LocalPolicyServices(source_id='review', instance_id='review', policy_root=tmp_path,
                                   image_leases=Leases())
    leases = services.image_leases
    assert leases.register_remote('r') == 'registered'
    services.close()
    with pytest.raises(RuntimeError):
        leases.register_remote('r')


@pytest.mark.parametrize('effect, patch', [
    ('reinitialize_policy', {'params.absent': 2}),
    ('reinitialize_policy', {'params.value': 3}),  # hot leaf
    ('reinitialize_policy', {'params.nested': 0}),  # mapping, not a leaf
    ('reinitialize_policy', {'params.cold': {'new': 1}}),
    ('reinitialize_policy', {'execution.mode': 'async'}),
    ('update_config', {'execution.call_every_actions': 2}),
])
def test_command_patch_rejection_preserves_binding(tmp_path, effect, patch):
    class Policy(Minimal):
        def edit(self):
            return patch

    cfg = config()
    cfg['params'].update(cold=1, nested={'leaf': 1})
    cfg['hot_reloadable'].append('execution.call_every_actions')
    cfg['tui_commands'] = {'edit': {'handler': 'edit', 'args': [], 'effect': effect}}
    with OfflinePolicySession(Policy, config=cfg, source_id='review', policy_root=tmp_path) as session:
        before = session.policy
        with pytest.raises(ValueError):
            session.command('edit')
        assert session.policy is before and session.config == cfg
        assert session.config_version == 1 and not session.paused


def test_optional_observation_rejection_is_nonmutating(tmp_path):
    from rc_policy_sdk import UnsupportedCapabilityError
    images = PolicyImages.from_arrays({})
    with OfflinePolicySession(Minimal, config=config(), source_id='review', policy_root=tmp_path) as session:
        with pytest.raises(UnsupportedCapabilityError):
            session.observe({}, images, observation_id='rejected', consumed_actions=9, control_epoch=2)
        result = session.step({}, [], images, observation_id='first', consumed_actions=0, control_epoch=1)
        assert result.chunk.actions.shape == (1, 14)


@pytest.mark.parametrize('change', [
    {'schema_version': 2},
    {'execution': {'mode': 'unknown', 'control_mode': 'qpos', 'call_every_actions': 1}},
    {'hot_reloadable': ['params.absent']},
])
def test_offline_rejects_invalid_manifest_before_loading_resources(tmp_path, change):
    started = []

    class Policy(Minimal):
        def initialize(self, config, *, services):
            started.append(True)
            super().initialize(config, services=services)

    with pytest.raises(ValueError):
        with OfflinePolicySession(Policy, config={**config(), **change}, source_id='review', policy_root=tmp_path):
            pass
    assert not started


def test_bad_reinitialize_manifest_keeps_ready_instance(tmp_path):
    cfg = config()
    with OfflinePolicySession(Minimal, config=cfg, source_id='review', policy_root=tmp_path) as session:
        before = session.policy
        candidate = copy.deepcopy(cfg)
        del candidate['params']['value']  # leaves a dangling hot_reloadable path
        with pytest.raises(ValueError):
            session.reinitialize(candidate)
        assert session.policy is before and session.state == 'READY' and not session.paused
