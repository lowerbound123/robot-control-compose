"""Task results are deferred metadata, never a second robot control path."""
import threading
from types import SimpleNamespace

import pytest
from rc_policy_sdk import FinishRequest, PauseRequest
from rc_policy_sdk.control import control_requests
from rc_policy_sdk.host_services import result_control
from rc_policy_sdk.results import merge_control
from runtime_worker_helpers import local_worker as local_worker
from worker_helpers import wait_response


def test_finish_is_explicit_and_keeps_first_result():
    first = FinishRequest('任务完成')
    assert merge_control(first, FinishRequest('later', outcome='terminated')) is first
    assert result_control(first, {'finish'}) == [
        {'type': 'finish', 'outcome': 'completed', 'message': '任务完成'}]


def test_finish_rejects_unnegotiated_hosts():
    with pytest.raises(RuntimeError, match='support'):
        result_control(FinishRequest('done'), {'pause'})


@pytest.mark.parametrize('kwargs', [{'message': 1}, {'message': 'done', 'outcome': 'unknown'}])
def test_finish_rejects_invalid_result(kwargs):
    with pytest.raises((TypeError, ValueError)):
        FinishRequest(**kwargs)


@pytest.mark.parametrize('pause_first', [False, True])
def test_pause_overrides_finish_regardless_of_order(pause_first):
    pause, finish = PauseRequest('operator'), FinishRequest('done')
    assert (merge_control(pause, finish) if pause_first else merge_control(finish, pause)) == pause


@pytest.mark.parametrize('invalid', [
    {'type': 'finish', 'outcome': 'other', 'message': ''},
    {'type': 'finish', 'outcome': 'completed', 'message': 2},
    {'type': 'finish', 'outcome': 'completed'},
    {'type': 'finish', 'outcome': 'completed', 'message': '', 'source': {'policy_id': 'spoof', 'cell': 1}},
])
def test_wire_rejects_invalid_or_forged_finish(invalid):
    with pytest.raises(ValueError):
        control_requests([invalid])


@pytest.mark.parametrize('mode', ['qpos', 'epos', 'mixed'])
def test_real_worker_transmits_finish_once_after_valid_actions(local_worker, mode):
    worker, request = local_worker("""
from rc_policy_sdk import BasePolicy, FinishRequest
class Policy(BasePolicy):
    def initialize(self, config, *, services):
        super().initialize(config, services=services)
        self.calls = 0
    def step(self, state, action_chunk, images, *, call):
        self.calls += 1
        control = FinishRequest('请检查抓取', outcome='terminated') if self.calls == 1 else None
        assert not images['head'].flags.writeable
        actions = ({'actions': [state['qpos']], 'modes': ['qpos']}
                   if self.policy_config['execution']['control_mode'] == 'mixed' else [state['qpos']])
        return self.make_result(actions, control=control)
""", mode=mode)
    worker.start()
    worker.submit(request)
    response = wait_response(worker)
    assert response['type'] == 'result', response
    assert response['images_released'] is True
    assert response['control_requests'] == [{'type': 'finish', 'outcome': 'terminated', 'message': '请检查抓取'}]
    worker.submit({**request, 'request_id': 2})
    assert not wait_response(worker).get('control_requests')


def test_sdk_nested_chain_keeps_all_stages_and_pause_priority(local_worker):
    worker, request = local_worker("""
from rc_policy_sdk import BasePolicy, PolicyChain, ActionChunk, PauseRequest, FinishRequest
class Stage(BasePolicy):
    def __init__(self, *, pause=False): self.pause = pause
    def step(self, state, action_chunk, images, *, call):
        control = PauseRequest('interrupted') if self.pause else FinishRequest('done')
        previous = action_chunk.actions[0] if isinstance(action_chunk, ActionChunk) else state['qpos']
        return self.make_result([[v + 1 for v in previous]], control=control)
class Policy(PolicyChain):
    def __init__(self):
        super().__init__([Stage, lambda: PolicyChain([lambda: Stage(pause=True), Stage])])
""")
    worker.start()
    worker.submit(request)
    response = wait_response(worker)
    assert response['type'] == 'result', response
    assert response['actions'] == [[4.] * 14]
    assert response['control_requests'] == [{'type': 'pause', 'reason': 'interrupted'}]


def test_finish_requires_negotiated_worker_capability(local_worker, monkeypatch):
    worker, request = local_worker("""
from rc_policy_sdk import BasePolicy
class Policy(BasePolicy):
    def step(self, state, action_chunk, images, *, call): return self.make_result([[0.] * 14])
""")
    receive = worker._receive
    def unnegotiated(packet):
        event = dict(packet['event'])
        if event['type'] == 'ready':
            event['runtime_tools'] = ['pause']
        elif event['type'] == 'result':
            event['control_requests'] = [{'type': 'finish', 'outcome': 'completed', 'message': ''}]
        receive({**packet, 'event': event})
    monkeypatch.setattr(worker, '_receive', unnegotiated)
    worker.start()
    worker.submit(request)
    response = wait_response(worker)
    assert response['type'] == 'error'
    assert 'finish' in response['error']
