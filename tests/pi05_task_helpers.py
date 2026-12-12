"""Pi05 task model and direct action fixtures."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from chunk_helpers import Model, images
from config_helpers import read_config
from pi05_helpers import checkpoint_fixture as native_fixture
from pi05_lift2_helpers import checkpoint_fixture as dev_fixture
from source_helpers import policy_case

ROOT = Path(__file__).resolve().parents[1]


class TaskModel(Model):
    def predict(self,qpos,frames,instruction):
        output = super().predict(qpos,frames,instruction)
        if instruction == getattr(self,'fail_task',None):
            raise RuntimeError('old task inference failed')
        output[:,0] = 2. if instruction == 'task B' else 1.
        return output


@pytest.fixture(params=[policy_case('pi05'), policy_case('pi05_lift2')])
def running(request,tmp_path):
    source=request.param
    spec=importlib.util.spec_from_file_location('task_'+source,ROOT/'policy'/source/'main.py')
    entry=importlib.util.module_from_spec(spec);spec.loader.exec_module(entry)
    manifest=read_config(ROOT/'policy'/source/'policy.yaml.example')
    path,*_= (native_fixture if source=='pi05' else dev_fixture)(tmp_path)
    manifest["params"]["model_config_path"] = str(path)
    model=TaskModel()
    from rc_policy_sdk.offline import LocalPolicyServices
    services = LocalPolicyServices(source_id=source, instance_id="task-test", policy_root=tmp_path)
    policy = entry.Policy(backend=model)
    policy.initialize(manifest, services=services)
    try: yield source,entry,manifest,policy,model
    finally:
        model.gate.set();policy.close();services.close()


def step(policy,chunk,count,epoch=1,version=1):
    from rc_policy_sdk import BasePolicy, PolicyCall
    metadata = dict(consumed_actions=count, control_epoch=epoch, config_version=version)
    if isinstance(policy, BasePolicy):
        call = PolicyCall(observation_id=str(count), context_id=policy.services.identity.context_id, **metadata)
        return policy.step({'qpos': np.full(14, count)}, chunk, images(), call=call).chunk.actions
    return policy.step({'qpos': np.full(14, count)}, chunk, images(), runtime=SimpleNamespace(**metadata))
