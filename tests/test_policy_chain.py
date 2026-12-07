"""Composition owns fresh children and preserves inputs, markers and failures."""
from dataclasses import replace
from pathlib import Path
import numpy as np
import pytest
from rc_policy_sdk import BasePolicy, PolicyCapabilities, PolicyChain, PolicyCall, PolicyImages, ActionChunk
from rc_policy_sdk.offline import LocalPolicyServices


CONFIG = {'params': {'value': 2}, 'execution': {'control_mode': 'qpos'}}
IMAGES = PolicyImages.from_arrays({})


def services():
    return LocalPolicyServices(source_id='chain', instance_id='chain', policy_root=Path('.'))


def call(binding, **kwargs):
    return PolicyCall('frame',0,1,1,binding.identity.context_id,**kwargs)


class Stage(BasePolicy):
    def step(self,state,action_chunk,images,*,call):
        return self.make_result(action_chunk)


def test_resume_capability_and_default_reset():
    seen=[]
    class Resume(Stage):
        capabilities=PolicyCapabilities(resume=True)
        def resume(self): seen.append('resume')
        def reset(self): seen.append('reset')
    class Reset(Stage):
        def reset(self): seen.append('default reset')
    pipeline=PolicyChain([Resume,Reset]);binding=services()
    pipeline.initialize(CONFIG,services=binding)
    try:
        pipeline.resume();assert seen==['resume','default reset']
        seen.clear();pipeline.reset();assert seen==['reset','default reset']
    finally: pipeline.close();binding.close()


@pytest.mark.parametrize('mode',['qpos','epos','mixed'])
def test_stages_receive_chunks_with_markers_and_unchanged_other_inputs(mode):
    state={'qpos':[0]*14}
    modes=('qpos','epos') if mode=='mixed' else (mode,mode)
    clipped=np.zeros((2,14),dtype=bool);clipped[0,1]=True
    seen=[]
    class First(Stage):
        def step(self,s,a,i,*,call):
            assert s is state and i is IMAGES
            seen.append(self)
            return self.make_result(ActionChunk(np.ones((2,14)),modes,clipped))
    class Last(Stage):
        def step(self,s,a,i,*,call):
            assert isinstance(a,ActionChunk) and a.clipped[0,1] and a.modes==modes
            seen.append(self)
            return self.make_result(a)
    p=PolicyChain([First,Last]);binding=services()
    p.initialize({'params':{},'execution':{'control_mode':mode}},services=binding)
    try:
        result=p.step(state,[],IMAGES,call=call(binding))
        assert result.chunk.clipped[0,1] and len({id(x) for x in seen})==2
    finally:p.close();binding.close()


def test_nested_factories_create_new_instances_and_only_final_can_defer():
    seen=[]
    class Record(Stage):
        def step(self,s,a,i,*,call):
            seen.append((self,call.defer_action_transition))
            return self.make_result([[1]*14])
    inner=lambda:PolicyChain([Record,Record])
    p=PolicyChain([inner,inner]);binding=services();p.initialize(CONFIG,services=binding)
    try:
        c=call(binding,defer_action_transition=True)
        p.step({},[],IMAGES,call=c)
        assert [value for obj,value in seen]==[False,False,False,True]
        assert len({id(obj) for obj,value in seen})==4 and c.defer_action_transition
    finally:p.close();binding.close()


@pytest.mark.parametrize('bad',[[],[[0]*13],[[float('nan')]*14]])
def test_invalid_intermediate_output_stops_next_stage(bad):
    seen=[]
    class Bad(Stage):
        def step(self,*args,call):return self.make_result(bad)
    class Next(Stage):
        def step(self,*args,call):seen.append(True)
    p=PolicyChain([Bad,Next]);binding=services();p.initialize(CONFIG,services=binding)
    try:
        with pytest.raises(RuntimeError,match='stage 1.*step'):p.step({},[],IMAGES,call=call(binding))
        assert not seen
    finally:p.close();binding.close()


@pytest.mark.parametrize('interrupt',[False,True])
def test_partial_initialize_cleanup_reverse_once(interrupt):
    events=[]
    class Resource(Stage):
        def __init__(self, name):self.name=name
        def initialize(self,c,*,services):
            super().initialize(c,services=services);events.append(('init',self.name))
            if self.name=='second':
                if interrupt: raise KeyboardInterrupt()
                raise ValueError('load failed')
        def close(self):events.append(('close',self.name))
    p=PolicyChain([lambda:Resource('first'),lambda:Resource('second'),lambda:Resource('third')]);binding=services()
    with pytest.raises(KeyboardInterrupt if interrupt else RuntimeError):p.initialize(CONFIG,services=binding)
    p.close();binding.close()
    assert events==[('init','first'),('init','second'),('close','second'),('close','first')]


def test_cleanup_failure_preserves_initialization_error_and_attempts_every_child():
    events=[]
    class First(Stage):
        def close(self):events.append('first')
    class Second(Stage):
        def initialize(self,c,*,services):super().initialize(c,services=services);raise ValueError('load failed')
        def close(self):events.append('second');raise ValueError('cleanup failed')
    p=PolicyChain([First,Second]);binding=services()
    with pytest.raises(RuntimeError) as caught:p.initialize(CONFIG,services=binding)
    assert 'load failed' in str(caught.value) and 'cleanup failed' in str(caught.value)
    assert events==['second','first'];binding.close()


def test_factory_returning_singleton_rejected_before_initialize():
    singleton=Stage();p=PolicyChain([lambda:singleton,lambda:singleton]);binding=services()
    with pytest.raises(RuntimeError,match='independent'):p.initialize(CONFIG,services=binding)
    assert not getattr(singleton,'_policy_initialized',False);binding.close()


def test_observe_opt_out_and_return_contract():
    seen=[]
    class Observer(Stage):
        capabilities=PolicyCapabilities(observe=True)
        def observe(self,state,images,*,call):seen.append(call)
    class NoObserve(Observer):
        def wants_observations(self):return False
    p=PolicyChain([Stage,Observer,NoObserve]);binding=services();p.initialize(CONFIG,services=binding)
    try:
        c=call(binding);assert p.wants_observations();p.observe({},IMAGES,call=c)
        assert len(seen)==1 and seen[0]==c and seen[0] is not c
    finally:p.close();binding.close()
