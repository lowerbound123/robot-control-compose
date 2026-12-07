"""Shipped ExamplePolicy with NumPy inputs and explicit call metadata."""
from config_helpers import read_config
import copy
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from threading import Event
from types import SimpleNamespace
import numpy as np
import pytest
from rc_policy_sdk import PolicyCall, PolicyImages, PauseRequest, FinishRequest, ActionChunk
from rc_policy_sdk.configuration import apply_patch
from rc_policy_sdk.images import ImagePool
from rc_policy_sdk.host_services import mapped_policy_images
from rc_policy_sdk.monitor import normalize_snapshot
from rc_policy_sdk.offline import LocalPolicyServices
from rc_example_policy import ExamplePolicy

ROOT=Path(__file__).resolve().parents[1]
EXAMPLE=ROOT/'policy/example'

@pytest.fixture
def example():return ExamplePolicy
@pytest.fixture
def config():return read_config(EXAMPLE/'policy.yaml.example')
@pytest.fixture
def images():
    return PolicyImages.from_arrays({name:np.full((2,3,3),value,np.uint8) for name,value in [('head',7),('left',19)]},
        timestamps={'head':12.5,'left':13.})
@pytest.fixture
def runtime():
    return PolicyCall('sample-42',5,9,3,'example-test')


def initialize(example, config, *, services=None):
    services=services or LocalPolicyServices(source_id='example',instance_id=config['id'],
        context_id='example-test',config_version=3,policy_root=EXAMPLE)
    policy=example();policy.initialize(config,services=services)
    return policy


@pytest.mark.parametrize('as_array',[False,True])
def test_nonempty_actions_are_detached_without_input_changes(example,config,images,runtime,as_array):
    actions=np.arange(42,dtype=np.float32).reshape(3,14)/7
    if not as_array:actions=actions.tolist()
    before=copy.deepcopy(actions);p=initialize(example,config)
    result=p.step({},actions,images,call=runtime)
    np.testing.assert_array_equal(result.chunk.actions,actions)
    np.testing.assert_array_equal(actions,before)
    info=p.monitor()
    assert info['calls']==1 and info['observation_id']=='sample-42'
    assert (info['consumed_actions'],info['control_epoch'],info['config_version'])==(5,9,3)
    p.close();p.services.close()


@pytest.mark.parametrize('mode',['qpos','epos','mixed'])
def test_empty_input_uses_feedback_in_each_frames_coordinates(example,config,images,runtime,mode):
    config['execution']['control_mode']=mode;config['params']['chunk_size']=3
    p=initialize(example,config);state={'qpos':[.25]*14,'eef':[-.5]*14}
    result=p.step(state,[],images,call=runtime)
    modes=('qpos','epos','qpos') if mode=='mixed' else (mode,)*3
    assert result.chunk.modes==modes
    np.testing.assert_array_equal(result.chunk.actions,[state['qpos' if m=='qpos' else 'eef'] for m in modes])
    repeated=p.step({},result.chunk,images,call=runtime)
    np.testing.assert_array_equal(repeated.chunk.actions,result.chunk.actions)
    p.close();p.services.close()


def test_observe_commands_monitor_detached_and_images_released(example,config,images,runtime,tmp_path):
    p=initialize(example,config)
    assert p.wants_observations()
    assert p.observe({},images,call=runtime) is None
    snapshot=normalize_snapshot(p.monitor());metadata=json.loads(snapshot['images'])
    assert snapshot['observations']==1 and metadata['head']['timestamp']==12.5
    assert metadata['head']['readonly'] and metadata['left']['sample']=='19'
    snapshot['observations']=-1;assert p.example()['observations']==1
    pool=ImagePool(tmp_path/'frames',cameras=('head',))
    try:
        for pixel in (7,8,9):
            pool.publish('head',np.full((2,3,3),pixel,np.uint8),float(pixel))
            with pool.acquire() as lease:
                with mapped_policy_images(lease.descriptors,p.services.identity.context_id) as mapped:
                    p.step({'qpos':[0]*14},[],mapped,call=runtime)
                    p.observe({},mapped,call=runtime)
            assert json.loads(p.monitor()['images'])['head']['sample']==str(pixel)
    finally:pool.close();p.close();p.services.close()


@pytest.mark.parametrize('key,value', [('message',1),('message',None),('log_every_n_calls',True),
    ('log_every_n_calls',0),('log_every_n_calls',1.5),('inference_delay_s',True),
    ('inference_delay_s',-1),('inference_delay_s',float('inf')),('reader_url',False)])
def test_invalid_business_config_rejected(example,config,key,value):
    config['params'][key]=value;before=copy.deepcopy(config);p=example()
    with pytest.raises(ValueError,match=key):p.validate_config(config,policy_root=EXAMPLE)
    with pytest.raises(ValueError,match=key):initialize(example,config)
    assert config==before


def test_config_identity_markers_reset_and_close(example,config,images,runtime,capsys):
    p=initialize(example,config);params=config['params']
    apply_patch(config,{'params.message':'热更新','params.log_every_n_calls':2})
    assert p.policy_config is config and config['params'] is params
    markers=np.zeros((1,14),dtype=bool);markers[0,1]=True
    incoming=ActionChunk(np.zeros((1,14)),('qpos',),markers)
    p.step({},incoming,images,call=runtime)
    assert capsys.readouterr().out==''
    result=p.step({},incoming,images,call=runtime)
    assert '热更新' in capsys.readouterr().out and result.chunk.clipped[0,1]
    p.reset();assert p.monitor()['calls']==0 and p.policy_config is config
    p.close();p.close();assert p.released;p.services.close()


@pytest.mark.parametrize('outcome',['pause','completed','terminated'])
def test_result_is_one_shot_and_reset_clears_pending_request(example,config,images,runtime,outcome):
    p=initialize(example,config);p.next_result(outcome,'demo')
    p.observe({},images,call=runtime)
    result=p.step({},[[0]*14],images,call=runtime)
    assert result.control==(PauseRequest('demo') if outcome=='pause' else FinishRequest('demo',outcome))
    assert p.step({},[[0]*14],images,call=runtime).control is None
    p.next_result(outcome,'stale');p.reset()
    assert p.step({},[[0]*14],images,call=runtime).control is None
    p.close();p.services.close()


def test_queued_control_does_not_change_inflight_call(example,config,images,runtime):
    entered,resume=Event(),Event()
    def read(*args):entered.set();assert resume.wait(3)
    p=initialize(example,config)
    p.services.image_leases=SimpleNamespace(descriptors=lambda _: {})
    p.reader=SimpleNamespace(read=read)
    with ThreadPoolExecutor(max_workers=1) as pool:
        running=pool.submit(p.step,{},[[0]*14],images,call=runtime)
        try:
            assert entered.wait(3);p.next_result('completed','next')
        finally:resume.set()
        assert running.result(3).control is None
    assert p.step({},[[0]*14],images,call=runtime).control==FinishRequest('next')
    p.close();p.services.close()


def test_parallel_observation_inference_and_monitor(example,config,images,runtime):
    p=initialize(example,config)
    def infer():
        for _ in range(30):p.step({},[[0]*14],images,call=runtime)
    def observe():
        for _ in range(30):p.observe({},images,call=runtime)
    def read():
        for _ in range(30):normalize_snapshot(p.monitor())
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs=[pool.submit(f) for f in (infer,observe,read,read)]
        for job in jobs:job.result(5)
    assert p.monitor()['calls']==p.monitor()['observations']==30
    p.close();p.services.close()
