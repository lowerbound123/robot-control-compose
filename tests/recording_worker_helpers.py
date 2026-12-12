"""Single and chained policy requests with recording frames."""
import json
from types import SimpleNamespace

import numpy as np
import pytest
from chain_helpers import add_chain, add_policy
from host_helpers import LocalPolicyProcess
from rc_policy_sdk.images import ImagePool
from robot_control.chain_process import ChainProcess
from robot_control.config import PolicyRegistry
from robot_control.process import PolicyProcess


def inference_request(request_id=41):
    return {'request_id': request_id, 'generation': 7, 'config_version': 2,
            'state': {'qpos': [0.] * 14}, 'action_chunk': [], 'images': {},
            'runtime': {'observation_id': 'obs-unique', 'consumed_actions': 3,
                        'chain_id': 'chain', 'chain_request_id': 9, 'cell': 2}}


def remote_worker(tmp_path, observer):
    worker = PolicyProcess(tmp_path / 'source', {'id': 'source-1', 'execution': {'control_mode': 'qpos'}},
                           2, host_socket='/tmp/unused-recording-host', on_trace=observer)
    worker._state = 'running'
    worker.runtime_id = 'runtime'
    worker.host = SimpleNamespace(enqueue=lambda packet: None)
    return worker


def receive_result(worker, request, **extras):
    message = {'type': 'result', **{key: request[key] for key in ('request_id', 'generation', 'config_version')},
               'actions': [[.5] * 14], 'images_released': True, **extras}
    worker._receive({'runtime_id': 'runtime', 'event': message})
    return message


def build_chain(tmp_path, events, *, delay=0., timeout=2., fail=False):
    for identity in ('a', 'b'):
        config = add_policy(tmp_path, identity)
        config['params'].update(delay=delay, fail=fail and identity == 'b')
        (tmp_path / identity / 'policy.yaml').write_text(json.dumps(config))
        (tmp_path / identity / 'main.py').write_text("""
import time
from rc_policy_sdk import BasePolicy
class Policy(BasePolicy):
    def step(self, state, action_chunk, images, *, call):
        params = self.policy_config['params']
        time.sleep(params['delay'])
        if params['fail']: raise ValueError('intentional failure')
        source = action_chunk[0] if action_chunk else state['qpos']
        return self.make_result([[value + 1 for value in source]])
""")
    add_chain(tmp_path, ['a', 'b', 'a'])
    record = PolicyRegistry(tmp_path).get('default_chain')
    return ChainProcess(record, process_factory=LocalPolicyProcess, on_trace=events.append,
                        init_timeout_s=3, inference_timeout_s=timeout, release_timeout_s=.2)


@pytest.fixture
def recording_frames(tmp_path):
    pool = ImagePool(tmp_path / 'frames', cameras=('head',))
    pool.publish('head', np.zeros((2, 3, 3), np.uint8), 12.)
    lease = pool.acquire()
    yield lease.descriptors
    lease.release()
    pool.close()
