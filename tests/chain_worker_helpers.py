"""Local host fixtures for native policy chains."""
import json
import sys
import time

import numpy as np
import pytest
from chain_helpers import add_chain, add_policy
from host_helpers import LocalPolicyProcess as PolicyProcess
from rc_policy_sdk.images import ImagePool
from robot_control.config import PolicyRegistry

SOURCE = '''
import json, time
from rc_policy_sdk import BasePolicy, PolicyCapabilities, PauseRequest, FinishRequest

def event(config, value):
    with open(config['params']['events'], 'a') as f: f.write(json.dumps([config['id'], value]) + '\\n')

class Policy(BasePolicy):
    capabilities = PolicyCapabilities(observe=True)
    def initialize(self, config, *, services):
        super().initialize(config, services=services)
        self.calls = 0
        event(config, 'initialize')
        if config['params'].get('fail_init'): raise ValueError('load failed')
    def step(self, state, action_chunk, images, *, call):
        config = self.policy_config
        self.calls += 1
        control = None
        event(config, 'policy')
        time.sleep(config['params'].get('delay', 0))
        if config['params'].get('fail'): raise ValueError('model failed')
        assert call.consumed_actions == 7
        assert not images['head'].flags.writeable
        mode = config['execution']['control_mode']
        rows = action_chunk['actions'] if mode == 'mixed' else action_chunk
        row = rows[0] if rows else state['qpos']
        row = [v * 10 if config['id'] == 'b' else v + self.calls for v in row]
        return self.make_result({'actions': [row], 'modes': ['qpos']} if mode == 'mixed' else [row], control=control)
    def reset(self):
        self.calls = 0
        event(self.policy_config, 'reset')
    def close(self):
        if hasattr(self, 'policy_config'): event(self.policy_config, 'release')
    def test(self): return [self.policy_config['id'], self.calls]
    def delay(self, seconds): time.sleep(seconds)
    def observe(self, state, images, *, call): event(self.policy_config, 'observe')
'''


def wait_for(function, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = function()
        if value:
            return value
        time.sleep(.005)
    pytest.fail('timed out')


@pytest.fixture
def setup_chain(tmp_path):
    def build(*, mode='qpos', delays=(0, 0), fail=None, fail_init=None, timeout=3):
        events = tmp_path / 'events'
        for index, identity in enumerate(('a', 'b')):
            config = add_policy(tmp_path, identity, mode=mode, commands={
                'test': {'handler':'test', 'args':[], 'timeout_s':1},
                'delay': {'handler':'delay', 'args':['float'], 'timeout_s':.05},
            })
            config['params'].update(events=str(events), delay=delays[index], fail=identity == fail, fail_init=identity == fail_init)
            (tmp_path / identity / 'policy.yaml').write_text(json.dumps(config))
            (tmp_path / identity / 'main.py').write_text(SOURCE)
            (tmp_path / identity / 'main.py').with_name("compose.yaml").write_text("services:\n  policy:\n    image: fixture:local\n")
        add_chain(tmp_path, ['a', 'b', 'a'])
        registry = PolicyRegistry(tmp_path)
        registry.get('a').version = 3
        registry.get('b').version = 5
        record = registry.get('default_chain')
        from robot_control.chain_process import ChainProcess
        children = []
        def factory(*args, **kwargs):
            child = PolicyProcess(*args, python_command=[sys.executable], **kwargs)
            children.append(child)
            return child
        worker = ChainProcess(record, process_factory=factory, init_timeout_s=4,
                              inference_timeout_s=timeout, release_timeout_s=.3)
        return worker, children, events
    return build


@pytest.fixture
def frames(tmp_path):
    pool = ImagePool(tmp_path / 'frames', cameras=('head',))
    pool.publish('head', np.zeros((2, 2, 3), np.uint8), 1.)
    lease = pool.acquire()
    yield {'request_id':1, 'generation':2, 'config_version':1,
           'state':{'qpos':[0]*14}, 'images':lease.descriptors, 'action_chunk':[],
           'runtime':{'consumed_actions':7}}
    lease.release()
    pool.close()


def rows(path):
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
