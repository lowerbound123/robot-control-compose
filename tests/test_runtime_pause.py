"""Explicit pause results and the real local worker transport."""
import sys
import threading
import json
from types import SimpleNamespace

import numpy as np
import pytest

from rc_policy_sdk.images import ImagePool
from rc_policy_sdk import PauseRequest
from rc_policy_sdk.host_services import result_control, HostPolicyServices
from host_helpers import LocalPolicyProcess as PolicyProcess
from test_process import wait_response
from test_native_chain_process import wait_for


def test_pause_is_explicit_result_data_without_a_runtime_control_method():
    request = PauseRequest('完成')
    assert result_control(request, {'pause'}) == [{'type': 'pause', 'reason': '完成'}]
    services = HostPolicyServices(SimpleNamespace(context_id='ctx'),
        source_id='test', instance_id='test', policy_root='.')
    assert not hasattr(services, 'pause') and not hasattr(services, 'finish')


def test_pause_requires_negotiated_host_capability_and_valid_reason():
    with pytest.raises(RuntimeError, match='support'):
        result_control(PauseRequest(''), ())
    with pytest.raises((TypeError, ValueError), match='reason'):
        PauseRequest(1)


@pytest.fixture
def local_worker(tmp_path):
    pool = ImagePool(tmp_path / "frames", cameras=("head",))
    pool.publish("head", np.zeros((2, 3, 3), np.uint8), 1.)
    lease = pool.acquire()
    workers = []

    def create(source, mode="qpos", commands=None):
        directory = tmp_path / f"policy-{len(workers)}"
        directory.mkdir()
        (directory / "main.py").write_text(source)
        (directory / "main.py").with_name("compose.yaml").write_text("services:\n  policy:\n    image: fixture:local\n")
        worker = PolicyProcess(directory, {"id": "pause-demo",
                               "execution": {"control_mode": mode}, "tui_commands": commands or {}},
                               python_command=[sys.executable], init_timeout_s=3,
                               inference_timeout_s=3, release_timeout_s=1)
        workers.append(worker)
        request = {"request_id": 1, "generation": 7, "config_version": 1,
                   "state": {"qpos": [1.] * 14, "eef": [2.] * 14},
                   "action_chunk": {"actions": [], "modes": []} if mode == "mixed" else [],
                   "images": lease.descriptors}
        return worker, request

    yield create
    for worker in reversed(workers):
        worker.close()
    lease.release()
    pool.close()


PAUSING_POLICY = """
from rc_policy_sdk import BasePolicy, PauseRequest
class Policy(BasePolicy):
    def initialize(self, config, *, services):
        super().initialize(config, services=services)
        self.calls = 0
    def step(self, state, action_chunk, images, *, call):
        self.calls += 1
        control = PauseRequest('task done') if self.calls == 1 else None
        mode = self.policy_config['execution']['control_mode']
        actions = ({'actions': [state['qpos'], state['eef']], 'modes': ['qpos', 'epos']}
                   if mode == 'mixed' else [state['eef'] if mode == 'epos' else state['qpos']])
        return self.make_result(actions, control=control)
"""



@pytest.mark.parametrize("mode", ["qpos", "epos", "mixed"])
def test_worker_transmits_pause_with_valid_actions_only_for_that_inference(local_worker, mode):
    worker, request = local_worker(PAUSING_POLICY, mode)
    worker.start()
    worker.submit(request)
    result = wait_response(worker)
    assert result["type"] == "result", result
    assert result["control_requests"] == [{"type": "pause", "reason": "task done"}]
    assert result["actions"] == ([[1.] * 14, [2.] * 14] if mode == "mixed"
                                  else [[2. if mode == "epos" else 1.] * 14])
    worker.submit({**request, "request_id": 2})
    second = wait_response(worker)
    assert second["type"] == "result", second
    assert not second.get("control_requests")
    assert worker.alive


def test_sdk_chain_runs_all_stages_and_merges_pause_requests(local_worker):
    source = """
from rc_policy_sdk import BasePolicy, PolicyChain, PauseRequest, ActionChunk
class Stage(BasePolicy):
    def initialize(self, config, *, services):
        super().initialize(config, services=services)
        self.calls = 0
    def step(self, state, action_chunk, images, *, call):
        self.calls += 1
        previous = action_chunk.actions[0] if isinstance(action_chunk, ActionChunk) else state['qpos']
        return self.make_result([[v + 1 for v in previous]],
            control=PauseRequest('stage done') if self.calls == 1 else None)
class Policy(PolicyChain):
    def __init__(self):
        super().__init__([Stage, lambda: PolicyChain([Stage, Stage])])
"""
    worker, request = local_worker(source)
    worker.start()
    worker.submit(request)
    result = wait_response(worker)
    assert result["type"] == "result", result
    assert result["actions"] == [[4.] * 14]
    assert result["control_requests"] == [{"type": "pause", "reason": "stage done"}]
    worker.submit({**request, "request_id": 2})
    assert not wait_response(worker).get("control_requests")


def test_initialize_observe_and_parallel_command_cannot_request_pause(local_worker):
    source = """
import threading
from rc_policy_sdk import BasePolicy, PolicyCapabilities, PauseRequest
class Policy(BasePolicy):
    capabilities = PolicyCapabilities(observe=True)
    def initialize(self, config, *, services):
        super().initialize(config, services=services)
        assert not hasattr(services, 'pause')
        self.entered, self.finish = threading.Event(), threading.Event()
        self.observed = False
    def step(self, state, action_chunk, images, *, call):
        self.entered.set()
        assert self.finish.wait(2), 'command did not run during inference'
        return self.make_result([state['qpos']], control=PauseRequest('valid inference'))
    def observe(self, state, images, *, call):
        assert self.entered.wait(1)
        assert not hasattr(self.services, 'pause')
        self.observed = True
    def probe(self):
        assert self.observed
        assert not hasattr(self.services, 'pause')
        self.finish.set()
        return 'command has no control side effects'
"""
    worker, request = local_worker(source, commands={'probe': {'handler': 'probe', 'args': [], 'timeout_s': 1}})
    worker.start()
    wait_for(lambda: worker.supports_observe)
    worker.submit(request)
    assert worker.observe({**request, 'request_id': 2})
    assert wait_for(worker.poll_observation)['type'] == 'observed'
    worker.submit_command('probe-1', 'probe', [])
    response = wait_for(worker.poll_command)
    if response['type'] == 'command_started':
        response = wait_for(worker.poll_command)
    assert response['result'] == 'command has no control side effects'
    result = wait_response(worker)
    assert result['type'] == 'result', result
    assert result['control_requests'] == [{'type': 'pause', 'reason': 'valid inference'}]


def test_pause_against_older_host_fails_explicitly(local_worker, monkeypatch):
    worker, request = local_worker(PAUSING_POLICY)
    from robot_control.host_client import HostClient
    send_request = HostClient.request

    def old_host(self, kind, **kwargs):
        if kind == 'load':
            kwargs['event'] = {key: value for key, value in kwargs['event'].items() if key != 'runtime_tools'}
        return send_request(self, kind, **kwargs)

    monkeypatch.setattr(HostClient, "request", old_host)
    worker.start()
    worker.submit(request)
    result = wait_response(worker)
    assert result["type"] == "error"
    assert "does not support pause" in result["error"]


@pytest.mark.parametrize("ending", ["return None", "return []", "raise ValueError('model failed')"])
def test_pause_does_not_hide_bad_output_or_callback_failure(local_worker, ending):
    source = f"""
from rc_policy_sdk import BasePolicy, PauseRequest
class Policy(BasePolicy):
    def step(self, state, action_chunk, images, *, call):
        control = PauseRequest('done')
        {ending}
"""
    worker, request = local_worker(source)
    worker.start()
    worker.submit(request)
    result = wait_response(worker)
    assert result["type"] == "error"
    assert "pause" not in result["error"], result
    assert not result.get("control_requests")


@pytest.mark.parametrize("controls,tools,expected", [
    (None, [], "result"),  # Ordinary v2 result without control capability.
    ([], ["pause"], "result"),
    ([{"type": "pause", "reason": "ok"}], ["pause"], "result"),
    ([{"type": "pause", "reason": "ok"}], [], "error"),
    ({"type": "pause", "reason": "bad container"}, ["pause"], "error"),
    ([{"type": "resume", "reason": "unsupported"}], ["pause"], "error"),
    ([{"type": "pause"}], ["pause"], "error"),
    ([{"type": "pause", "reason": 5}], ["pause"], "error"),
    ([{"type": "pause", "reason": "one"}] * 2, ["pause"], "error"),
    ([{"type": "pause", "reason": "ok", "source": {"policy_id": "spoof", "cell": 1}}], ["pause"], "error"),
])
def test_supervisor_validates_result_control_metadata(local_worker, monkeypatch, controls, tools, expected):
    worker, request = local_worker("""
from rc_policy_sdk import BasePolicy
class Policy(BasePolicy):
    def step(self, state, action_chunk, images, *, call):
        return self.make_result([[0.] * 14])
""")
    receive = worker._receive

    def raw_metadata(packet):
        # Alter decoded metadata at the actual HostClient consumer boundary.
        # The real host still owns execution, identities and exit proof.
        event = dict(packet['event'])
        if event['type'] == 'ready':
            event['runtime_tools'] = tools
        elif event['type'] == 'result':
            event.pop('control_requests', None)
            if controls is not None:
                event['control_requests'] = controls
        receive({**packet, 'event': event})

    monkeypatch.setattr(worker, '_receive', raw_metadata)
    worker.start()
    worker.submit(request)
    result = wait_response(worker)
    assert result["type"] == expected, result
    if expected == "error":
        assert "control_requests" in result["error"] or "runtime_tools" in result["error"]
