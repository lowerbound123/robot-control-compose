import json
import sys
import threading
import time

import numpy as np
import pytest

from rc_policy_sdk.images import ImagePool
from robot_control.config import PolicyRegistry
from host_helpers import LocalPolicyProcess as PolicyProcess
from test_chain_config import add_chain, add_policy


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


@pytest.mark.parametrize('mode', ['qpos', 'epos', 'mixed'])
def test_real_chain_isolates_workers_and_maps_versions_and_commands(setup_chain, frames, mode):
    worker, children, events = setup_chain(mode=mode)
    if mode == 'mixed': frames['action_chunk'] = {'actions':[], 'modes':[]}
    try:
        worker.start()
        assert len(children) == 3
        assert [child.config['id'] for child in children] == ['a-0', 'b', 'a-1']
        assert len({child.pid for child in children}) == 3
        assert len({child.host.instance_id for child in children}) == 3
        worker.submit(frames)
        result = wait_for(worker.poll)
        assert result['type'] == 'result', result
        assert result['actions'] == [[11.]*14]
        assert result['config_version'] == 1 and result['generation'] == 2
        assert [item[0] for item in rows(events) if item[1] == 'policy'] == ['a-0','b','a-1']
        for name, expected in [('a-0-test',['a-0',1]), ('b-test',['b',1]), ('a-1-test',['a-1',1])]:
            worker.submit_command(name, name, [])
            message = wait_for(worker.poll_command)
            if message['type'] == 'command_started': message = wait_for(worker.poll_command)
            assert message['result'] == expected
        wait_for(lambda: worker.supports_observe)
        assert worker.observe(frames)
        assert wait_for(worker.poll_observation)['type'] == 'observed'
        worker.reset_context()
        worker.submit({**frames, 'request_id':2})
        assert wait_for(worker.poll)['actions'] == [[11.]*14]
    finally:
        worker.close()
    assert sorted(item[0] for item in rows(events) if item[1] == 'release') == ['a-0','a-1','b']
    assert sorted(item[0] for item in rows(events) if item[1] == 'observe') == ['a-0','a-1','b']
    assert not worker.alive
    worker.close()


def test_pause_finishes_current_reader_without_starting_next_stage(setup_chain, frames):
    worker, _, events = setup_chain(delays=(.15, 0))
    try:
        worker.start()
        worker.submit(frames)
        wait_for(lambda: ['a-0','policy'] in rows(events))
        worker.cancel_inference()
        assert wait_for(worker.poll)['type'] == 'cancelled'
        assert ['b','policy'] not in rows(events)
        worker.reset_context()
        worker.submit({**frames,'request_id':2})
        assert wait_for(worker.poll)['actions'] == [[11.]*14]
    finally:
        worker.close()


@pytest.mark.parametrize('failure', ['timeout', 'model'])
def test_whole_chain_deadline_and_stage_failure_short_circuit(setup_chain, frames, failure):
    worker, _, events = setup_chain(delays=(.10,.10) if failure == 'timeout' else (0,0),
                                   fail='b' if failure == 'model' else None,
                                   timeout=.16 if failure == 'timeout' else 3)
    try:
        worker.start()
        worker.submit(frames)
        result = wait_for(worker.poll)
        assert result['type'] == 'error', result
        assert 'b' in result['error'] and 'cell 2' in result['error']
        assert 'timeout' in result['error'] if failure == 'timeout' else 'model failed' in result['error']
    finally:
        worker.close()
    assert rows(events).count(['a-0','policy']) == 1


def test_partial_initialization_failure_closes_all_workers(setup_chain):
    worker, children, events = setup_chain(fail_init='b')
    with pytest.raises(RuntimeError, match='b.*load failed'):
        worker.start()
    worker.close()
    assert not any(child.alive for child in children)
    assert rows(events).count(['a-0','release']) == 1


def test_command_timeout_is_fatal_for_aggregate(setup_chain):
    worker, _, _ = setup_chain()
    try:
        worker.start()
        worker.submit_command('sleep', 'a-0-delay', [.3])
        message = wait_for(worker.poll_command)
        if message['type'] == 'command_started': message = wait_for(worker.poll_command)
        assert message['type'] == 'command_timeout'
        assert message['fatal'] is True
        with pytest.raises(RuntimeError): worker.submit_command('test', 'test', [])
    finally:
        worker.close()


def test_observation_error_waits_for_every_image_reader(setup_chain, frames, tmp_path):
    worker, _, events = setup_chain()
    gate = tmp_path / 'observation-finished'
    observer = """
from pathlib import Path
class Policy(Policy):
    def observe(self, state, images, *, call):
        config = self.policy_config
        event(config, 'observe-start')
        if config['id'] == 'b':
            while not Path(GATE).exists():
                assert int(images['head'][0,0,0]) == 0
                time.sleep(.005)
        event(config, 'observe-done')
        if config['id'] == 'a-0': raise ValueError('observer failed')
""".replace('GATE', repr(str(gate)))
    for member in worker.record.members:
        (member.directory / 'main.py').write_text(SOURCE + observer)
        (member.directory / 'main.py').with_name("compose.yaml").write_text("services:\n  policy:\n    image: fixture:local\n")
    try:
        worker.start()
        wait_for(lambda: worker.supports_observe)
        assert worker.observe(frames)
        wait_for(lambda: ['a-0','observe-done'] in rows(events) and ['b','observe-start'] in rows(events))
        assert worker.poll_observation() is None, 'failed A cannot acknowledge live B image reader'
        worker.begin_member_reload('a-1')
        with pytest.raises(TimeoutError, match='b'):
            worker.wait_other_readers('a-1', time.monotonic() + .05, threading.Event())
        assert worker.poll_observation() is None and worker.member_workers()['b'].runnable
        gate.touch()
        response = wait_for(worker.poll_observation)
        assert response['type'] == 'observation_error' and 'a' in response['error']
        assert ['b','observe-done'] in rows(events)
        worker.wait_other_readers('a-1', time.monotonic() + 1, threading.Event())
    finally:
        gate.touch()
        worker.close()


def test_external_resource_rpc_uses_exact_member_owner(setup_chain, frames):
    worker, children, _ = setup_chain()
    messages = []
    class Resources:
        def handle(self, owner, message):
            assert owner in children and owner.config['id'] in message['remote_id']
            messages.append(dict(message))
            return {'retained':True}
    worker.resources = Resources()
    rpc_source = """
class Policy(Policy):
    def initialize(self, config, *, services):
        super().initialize(config, services=services)
        services.image_leases.register_remote('same-id', 'http://localhost:1', config['id'], 'model')
    def step(self, state, action_chunk, images, *, call):
        leases = self.services.image_leases
        leases.retain_remote('same-id', 'inference', leases.descriptors(images))
        leases.release_images('same-id', 'inference')
        return self.make_result([state['qpos']])
"""
    for member in worker.record.members:
        (member.directory / 'main.py').write_text(SOURCE + rpc_source)
        (member.directory / 'main.py').with_name("compose.yaml").write_text("services:\n  policy:\n    image: fixture:local\n")
    try:
        worker.start()
        worker.submit(frames)
        assert wait_for(worker.poll)['type'] == 'result'
        registered = [msg['remote_id'] for msg in messages if msg['method'] == 'register']
        assert len(set(registered)) == 3
        assert [msg['remote_id'] for msg in messages if msg['method'] == 'retain'] == [registered[0],registered[1],registered[2]]
        assert [msg['remote_id'] for msg in messages if msg['method'] == 'released'] == [registered[0],registered[1],registered[2]]
    finally:
        worker.close()


def test_cancel_during_second_initialize_cleans_first_and_current_worker(setup_chain, tmp_path):
    worker, children, _ = setup_chain()
    entered = tmp_path / 'initializing'
    second = worker.record.members[1].directory / 'main.py'
    second.write_text(SOURCE + f"""
from pathlib import Path
class Policy(Policy):
    def initialize(self, config, *, services):
        super().initialize(config, services=services)
        Path({str(entered)!r}).touch()
        time.sleep(20)
""")
    cancel = threading.Event()
    errors = []
    def start():
        try: worker.start(cancel_event=cancel)
        except Exception as exc: errors.append(exc)
    thread = threading.Thread(target=start)
    thread.start()
    try:
        wait_for(entered.exists)
        cancel.set()
        thread.join(8)
        assert not thread.is_alive() and errors
        assert not any(child.alive for child in children)
    finally:
        cancel.set()
        worker.close()
        thread.join(8)


def test_start_twice_is_rejected_without_replacing_live_workers(setup_chain):
    worker, children, _ = setup_chain()
    try:
        worker.start()
        pids = [child.pid for child in children]
        with pytest.raises(RuntimeError, match='start'):
            worker.start()
        assert [child.pid for child in children] == pids
    finally:
        worker.close()
        # Also clean up the original workers if this regression is reproduced.
        for child in children:
            child.close()


def test_legacy_qpos_worker_result_without_modes_remains_supported(tmp_path, frames):
    from robot_control.chain_process import ChainProcess
    root = tmp_path / 'legacy-policy'
    root.mkdir()
    add_policy(root, 'legacy')
    record = PolicyRegistry(root).propose_chain(['legacy'])
    class LegacyChild:
        supports_observe = False
        release_error = None
        def __init__(self, directory, config, version, **kwargs):
            self.alive = False
            self.config_version = version
            self.response = None
        def start(self, cancel_event=None): self.alive = True
        def submit(self, request):
            self.response = {**{key:request[key] for key in ('request_id','generation','config_version')},
                             'type':'result','images_released':True, 'actions':[[.5]*14]}
        def poll(self):
            result, self.response = self.response, None
            return result
        def close(self): self.alive = False; return False
    worker = ChainProcess(record, process_factory=LegacyChild)
    try:
        worker.start()
        worker.submit(frames)
        result = wait_for(worker.poll)
        assert result['type'] == 'result', result
        assert result['actions'] == [[.5]*14] and result['modes'] == ['qpos']
    finally:
        worker.close()
