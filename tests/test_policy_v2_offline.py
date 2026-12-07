"""Focused v2 boundaries: no transport, explicit results and object lifetimes."""
import copy
import gc
from pathlib import Path
import subprocess
import sys
import weakref

import numpy as np
import pytest

from rc_policy_sdk import (BasePolicy, PolicyCapabilities, PolicyCall, PolicyImages,
                           PolicyChain, PolicyEvent, PauseRequest, FinishRequest,
                           PolicyResult, ActionChunk, UnsupportedCapabilityError)
from rc_policy_sdk.loader import validate_policy_class, load_policy_class
from rc_policy_sdk.offline import OfflinePolicySession, LocalPolicyServices, InMemoryGlobalState
from rc_policy_sdk.global_data import GlobalStateConflict
from rc_policy_sdk.testing import example_config
from rc_example_policy import ExamplePolicy
from rc_hold_policy import HoldPolicy

ROOT = Path(__file__).resolve().parents[1]
EMPTY = PolicyImages.from_arrays({})
STATE = {'qpos': np.arange(14), 'eef': np.zeros(14)}


def config(source='example'):
    return example_config(ROOT / 'policy' / source)


def session(factory=ExamplePolicy, **kwargs):
    return OfflinePolicySession(factory, config=kwargs.pop('config', config()),
        source_id='example', policy_root=ROOT/'policy/example', **kwargs)


def step(s, consumed=0, epoch=1, **kwargs):
    return s.step(STATE, [], EMPTY, observation_id='frame', consumed_actions=consumed,
                  control_epoch=epoch, **kwargs)


def test_owned_images_and_immutable_call():
    frame = np.zeros((2, 3, 3), dtype=np.uint8)
    images = PolicyImages.from_arrays({'head': frame}, timestamps={'head': 0.})
    frame[:] = 1
    assert not images['head'].any() and not images['head'].flags.writeable
    assert images.metadata['head'].timestamp == 0.
    with pytest.raises(ValueError):
        PolicyImages.from_arrays({'head': frame})
    source = {'nested': [1, {'count': 2}]}
    call = PolicyCall('a', 0, 1, 1, 'ctx', action_stats=source)
    source['nested'][1]['count'] = 9
    assert call.action_stats['nested'][1]['count'] == 2
    with pytest.raises(TypeError):
        call.action_stats['nested'][1]['count'] = 3
    for data in ({'consumed_actions': True}, {'config_version': 0}, {'action_stats': {'x': float('nan')}}):
        args = dict(observation_id='x', consumed_actions=0, control_epoch=1, config_version=1, context_id='ctx')
        args.update(data)
        with pytest.raises(ValueError): PolicyCall(**args)


def test_state_sequence_config_reference_and_stale_metadata():
    original = config()
    with session(config=original) as s:
        active, params = s.config, s.config['params']
        assert active is not original
        assert step(s).chunk.actions.shape == (1, 14)
        step(s, 0)
        step(s, 3)
        with pytest.raises(ValueError): step(s, 2)
        step(s, 0, 2)
        s.configure('params.message', 'next')
        assert s.config is active and s.config['params'] is params
        assert s.policy.policy_config is active and s.config_version == 2
        assert not s.paused
        with pytest.raises(ValueError): step(s, 0, 2, config_version=1)
        with pytest.raises(ValueError): step(s, 0, 2, context_id='old')
        s.configure('params.reset_token', '1')
        assert s.paused
        with pytest.raises(RuntimeError, match='paused'): step(s, 0, 2)
        s.resume()
        step(s, 1, 2)
        with pytest.raises(ValueError): step(s, 0, 2)


def test_control_results_pause_and_unsupported_cold_command_are_explicit():
    with session() as s:
        s.command('next-result', 'completed', 'done')
        assert step(s).control == FinishRequest('done')
        assert s.paused
        before = copy.deepcopy(s.config)
        old = s.policy
        with pytest.raises(UnsupportedCapabilityError): s.command('set-chunk-size', 9)
        assert s.policy is old and s.config == before and s.paused
        s.resume()
        s.command('next-result', 'pause', 'inspect')
        result = step(s)
        assert result.control == PauseRequest('inspect') and len(result.chunk.actions) == 1


def test_reinitialize_drops_bound_object_before_new_initialize():
    references = []
    class Observed(ExamplePolicy):
        def initialize(self, config, *, services):
            if references:
                gc.collect()
                assert references[-1]() is None
            super().initialize(config, services=services)
            references.append(weakref.ref(self))
    with session(Observed) as s:
        old_services = s.services
        context = old_services.identity.context_id
        s.command('reinitialize-chunk-size', 4)
        assert s.paused and s.config_version == 2
        assert s.services.identity.context_id != context and references[0]() is None
        with pytest.raises(RuntimeError): old_services.globals.snapshot()
        with pytest.raises(RuntimeError): old_services.events.emit(PolicyEvent(1, 'test', 'late', None, 'info', {}))
        s.resume()
        assert step(s).chunk.actions.shape == (4, 14)


def test_failed_initialize_closes_once_with_services_still_valid():
    closed = []
    class Broken(HoldPolicy):
        def initialize(self, config, *, services):
            super().initialize(config, services=services)
            raise ValueError('load failed')
        def close(self):
            closed.append(self.services.globals.snapshot())
    with pytest.raises(ValueError, match='load failed'):
        session(Broken, config=config('hold'))
    assert len(closed) == 1


def test_failed_apply_cannot_resume_and_rejected_prepare_preserves_state():
    class BrokenReset(ExamplePolicy):
        def reset(self): raise ValueError('reset failed')
    with session(BrokenReset) as s:
        active = copy.deepcopy(s.config)
        with pytest.raises(ValueError): s.configure('params.chunk_size', '0')
        assert s.state == 'READY' and s.config == active and not s.paused
        with pytest.raises(ValueError): s.configure('params.reset_token', '1')
        assert s.state == 'FAILED'
        with pytest.raises(RuntimeError): s.resume()


def test_shared_globals_cas_detached_snapshots_and_context_events():
    store = InMemoryGlobalState({'note': {'value': 1}})
    with session(globals=store) as first, session(globals=store) as second:
        version, snapshot = first.services.globals.snapshot()
        snapshot['note']['value'] = 8
        assert store.snapshot()[1]['note']['value'] == 1
        first.services.globals.patch({'note': 'one'}, expected_version=version)
        with pytest.raises(GlobalStateConflict): second.services.globals.patch({'note': 'two'}, expected_version=version)
        first.configure('params.message', 'next')
        first.services.events.emit(PolicyEvent(1, 'test', 'background', None, 'info', {'source_version': 1}))
        assert first.services.events.records[0]['config_version'] == 2
        first.close()
        assert second.services.globals.snapshot()[1]['note'] == 'one'


def test_reader_requires_supported_service_before_factory_or_network():
    def reader(*args): pytest.fail('reader factory must not run')
    c = config(); c['params']['reader_url'] = 'https://example.invalid'
    with pytest.raises(UnsupportedCapabilityError): session(lambda: ExamplePolicy(reader_factory=reader), config=c)


def test_class_loader_rejects_legacy_instances_bad_hooks_and_false_capabilities(tmp_path):
    (tmp_path/'main.py').write_text('def initialize(config): return {}\n')
    with pytest.raises(TypeError): load_policy_class(tmp_path)
    with pytest.raises(TypeError): validate_policy_class(HoldPolicy())
    class Bad(HoldPolicy):
        capabilities = PolicyCapabilities(observe=True)
    with pytest.raises(TypeError): validate_policy_class(Bad)
    class Async(HoldPolicy):
        async def step(self, state, action_chunk, images, *, call): pass
    with pytest.raises(TypeError): validate_policy_class(Async)
    class Wrong(HoldPolicy):
        def step(self, state): pass
    with pytest.raises(TypeError): validate_policy_class(Wrong)
    class Bare(HoldPolicy):
        def step(self, state, action_chunk, images, *, call): return np.zeros((1,14))
    with session(Bare, config=config('hold')) as s:
        with pytest.raises(TypeError, match='PolicyResult'): step(s)


def test_chain_control_priority_all_stages_and_independent_instances():
    seen = []
    class Finish(HoldPolicy):
        def step(self, state, action_chunk, images, *, call):
            seen.append((self, call))
            return self.make_result(np.zeros((1,14)), FinishRequest('first'))
    class Pause(Finish):
        def step(self, state, action_chunk, images, *, call):
            assert isinstance(action_chunk, ActionChunk)
            seen.append((self, call))
            return self.make_result(action_chunk, PauseRequest('wait'))
    with session(lambda: PolicyChain([Finish, Finish, Pause]), config=config('hold')) as s:
        assert step(s).control == PauseRequest('wait')
        assert len({id(p) for p, c in seen}) == 3
        assert len({id(c) for p, c in seen}) == 3
    class Fail(HoldPolicy):
        def step(self, *args, call): raise ValueError('later failure')
    with session(lambda: PolicyChain([Finish, Fail]), config=config('hold')) as s:
        with pytest.raises(RuntimeError, match='later failure'): step(s)
        assert s.last_control is None


def test_chain_validates_all_before_resources_or_closing_old_children():
    activity = []
    class Resource(HoldPolicy):
        def initialize(self, config, *, services):
            activity.append('init'); super().initialize(config, services=services)
        def close(self): activity.append('close')
    class Reject(Resource):
        def validate_config(self, candidate, *, policy_root):
            if candidate['params']['chunk_size'] == 9: raise ValueError('reject')
    with session(lambda: PolicyChain([Resource, Reject]), config=config('hold')) as s:
        assert activity == ['init','init']
        c = copy.deepcopy(s.config);c['params']['chunk_size'] = 9
        with pytest.raises(RuntimeError, match='reject'): s.reinitialize(c)
        assert activity == ['init','init'] and s.state == 'READY'
        step(s)
    assert activity == ['init','init','close','close']


def test_core_import_and_hold_call_without_transport(tmp_path):
    paths = [str(ROOT/'packages/policy-sdk/src'),str(ROOT/'policy/hold/src')]
    code = '''
import sys
sys.path[:0] = PATHS
class Guard:
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in {'socket','posix_ipc','robot_control','rclpy','torch'} or fullname in {'rc_policy_sdk.worker','rc_policy_sdk.runtime','rc_policy_sdk.images','rc_policy_sdk.global_state','rc_policy_sdk.wire'}:
            raise AssertionError('forbidden import: '+fullname)
sys.meta_path.insert(0, Guard())
from rc_policy_sdk import PolicyImages
from rc_policy_sdk.offline import OfflinePolicySession
from rc_hold_policy import HoldPolicy
config={'schema_version':3,'id':'hold','execution':{'mode':'sync','control_mode':'qpos','call_every_actions':1},'params':{'chunk_size':2},'hot_reloadable':[]}
with OfflinePolicySession(HoldPolicy,config=config,source_id='hold',policy_root='.') as s:
    result=s.step({'qpos':[0]*14},[],PolicyImages.from_arrays({}),observation_id='x',consumed_actions=0,control_epoch=1)
    assert result.chunk.actions.shape==(2,14)
'''.replace('PATHS',repr(paths))
    subprocess.run([sys.executable,'-I','-c',code],cwd=tmp_path,check=True)


def test_offline_table_effect_and_plain_command_snapshot_validation():
    from rc_policy_sdk import Table, TableOutput
    class Commands(ExamplePolicy):
        def table_patch(self):
            return TableOutput({'params.message': 'table'}, [Table(columns=['value'], rows=[['table']])])
        def invalid(self): return {'x': float('nan')}
    c=config()
    c['tui_commands']['table-patch']={'handler':'table_patch','args':[],'effect':'update_config'}
    c['tui_commands']['invalid']={'handler':'invalid','args':[]}
    with session(Commands,config=c) as s:
        result=s.command('table-patch')
        assert isinstance(result,TableOutput) and s.config['params']['message']=='table'
        result.result['params.message']='mutated'
        assert s.config['params']['message']=='table'
        with pytest.raises(ValueError):s.command('invalid')
        assert s.state=='READY'


def test_actual_chain_objects_are_validated_before_any_initialize():
    activity=[];count=[0]
    class Sometimes(HoldPolicy):
        def __init__(self):count[0]+=1;self.number=count[0]
        def validate_config(self,candidate,*,policy_root):
            if self.number==4:raise ValueError('actual object rejected')
        def initialize(self,c,*,services):
            activity.append('init');super().initialize(c,services=services)
    binding=LocalPolicyServices(source_id='hold',instance_id='hold',policy_root=ROOT/'policy/hold')
    p=PolicyChain([Sometimes,Sometimes])
    with pytest.raises(RuntimeError,match='actual object rejected'):p.initialize(config('hold'),services=binding)
    assert not activity
    p.close();binding.close()


def test_image_dtype_and_chain_observation_return_contract():
    for dtype in ('U4','S4','complex64','datetime64[ns]','object'):
        with pytest.raises((TypeError,ValueError)):
            PolicyImages.from_arrays({'head':np.zeros((2,3),dtype=dtype)},timestamps={'head':0.})
    class Bad(ExamplePolicy):
        def wants_observations(self):return 1
    c=config();c.pop('tui_commands')
    with session(lambda:PolicyChain([ExamplePolicy,Bad]),config=c) as s:
        with pytest.raises(TypeError):s.policy.wants_observations()


def test_injected_lease_service_binding_is_revoked_per_context():
    class Reader:
        supported=True
        def descriptors(self,images):return {'reader':'test'}
    reader=Reader()
    a=LocalPolicyServices(source_id='example',instance_id='a',policy_root='.',image_leases=reader)
    b=LocalPolicyServices(source_id='example',instance_id='b',policy_root='.',image_leases=reader)
    a.close()
    with pytest.raises(RuntimeError):a.image_leases.descriptors(EMPTY)
    assert b.image_leases.descriptors(EMPTY)=={'reader':'test'}
    b.close()


def test_export_projection_commit_failure_is_not_resumable():
    class Exporting(ExamplePolicy):
        capabilities=PolicyCapabilities(observe=True,monitor=True,configure=True,export_config=True)
        def export_config(self,snapshot):
            if snapshot['params']['message']=='broken':raise ValueError('export failed')
            return {'policy':snapshot,'settings':{},'files':[]}
    with session(Exporting) as s:
        projection=s.export_config();projection['policy']['params']['message']='external mutation'
        assert s.config['params']['message']=='example'
        with pytest.raises(ValueError,match='export failed'):s.configure('params.message','broken')
        assert s.state=='FAILED'
        with pytest.raises(RuntimeError):s.resume()
