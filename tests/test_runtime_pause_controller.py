"""Pause effects must be consumed by the control thread before installing actions."""
import copy

import numpy as np
import pytest

from test_controller import setup_controller as setup_controller, ready, until
from test_chain_controller import native_controller as native_controller, operation


def finish(worker, *, pause=True, modes=None, request=None, actions=None, **extra):
    request = request or worker.requests[-1]
    response = {'type': 'result', 'images_released': True, **{key: request[key] for key in ('request_id', 'generation', 'config_version')},
                'actions': actions if actions is not None else [[.8] * 14] * 8, **extra}
    if pause:
        response['control_requests'] = [{'type': 'pause', 'reason': 'task complete'}]
    if modes is not None:
        response['modes'] = modes
    worker.responses.put(response)


@pytest.mark.parametrize('scheduling', ['sync', 'async'])
@pytest.mark.parametrize('mode', ['qpos', 'epos', 'mixed'])
def test_pause_result_never_installs_or_trims_and_retains_worker(setup_controller, scheduling, mode):
    controller, robot, _ = setup_controller
    config = copy.deepcopy(controller.registry.get('first').config)
    config['execution'].update(mode=scheduling, control_mode=mode)
    controller.registry.commit('first', config)
    controller.registry.save('first')
    worker = ready(controller)
    operation(controller, controller.submit('resume'))
    until(lambda: len(worker.requests) == 1)
    action_mode = 'epos' if mode != 'qpos' else 'qpos'
    finish(worker, pause=False, actions=[[.1] * 14] * 100, modes=[action_mode] * 100)
    until(lambda: len(worker.requests) == 2)
    consumed = controller.status()['consumed']
    if scheduling == 'async':
        until(lambda: controller.status()['consumed'] > consumed)
    with controller._lock:
        held = copy.deepcopy(controller.limiter.commands())
        consumed = controller.buffer.consumed
        generation = controller.buffer.generation
        finish(worker, modes=[action_mode] * 8)
    until(lambda: controller.status()['state'] == 'paused')
    assert controller.status()['consumed'] == consumed
    assert controller.status()['generation'] == generation + 1
    assert controller.status()['queue_remaining'] == 0
    assert not controller.status()['in_flight']
    assert controller.limiter.commands() == held
    assert worker is controller._worker and worker.alive and not worker.closed
    assert len(worker.requests) == 2
    assert not any(np.allclose(command, .8) for command in robot.commands)
    assert any('task complete' in event['message'] for event in controller.read_events()['events'])
    resets = worker.resets
    operation(controller, controller.submit('resume'))
    until(lambda: len(worker.requests) == 3)
    assert worker.resets == resets + 1
    assert worker is controller._worker


@pytest.mark.parametrize('action', ['pause', 'take', 'policy switch second', 'exit'])
def test_late_pause_result_cannot_override_manual_control_or_lifecycle(setup_controller, action):
    controller, _, _ = setup_controller
    worker = ready(controller)
    operation(controller, controller.submit('resume'))
    until(lambda: len(worker.requests) == 1)
    request = worker.requests[-1]
    operation(controller, (controller.submit_control(action) if action in ("take", "return") else controller.submit(action)))
    before = controller.status()
    finish(worker, request=request)
    if action not in ('exit', 'policy switch second'):
        until(lambda: not controller.status()['in_flight'])
    after = controller.status()
    assert (after['state'], after['control_owner'], after['policy'], after['generation']) == (
        before['state'], before['control_owner'], before['policy'], before['generation'])
    assert not any('task complete' in event['message'] for event in controller.read_events()['events'])


@pytest.mark.parametrize('invalid', ['actions', 'generation', 'config_version', 'controls'])
def test_pause_never_masks_invalid_result(setup_controller, invalid):
    controller, _, _ = setup_controller
    worker = ready(controller)
    operation(controller, controller.submit('resume'))
    until(lambda: len(worker.requests) == 1)
    with controller._lock:
        finish(worker)
        response = worker.responses.get_nowait()
        if invalid == 'controls':
            response['control_requests'] = [{'type': 'resume', 'reason': 'bad'}]
        else:
            response[invalid] = [] if invalid == 'actions' else 999
        worker.responses.put(response)
    until(lambda: controller.status()['state'] == 'fault')
    assert controller.status()['consumed'] == 0
    assert not any('task complete' in event['message'] for event in controller.read_events()['events'])


def test_runtime_pause_cancels_pending_configuration_bound_to_old_generation(setup_controller):
    controller, _, _ = setup_controller
    worker = ready(controller)
    operation(controller, controller.submit('resume'))
    until(lambda: len(worker.requests) == 1)
    pending = controller.submit('policy first config set params.value 2')
    until(lambda: controller._operation is not None)
    with controller._lock:
        assert controller._operation['kind'] == 'configure'
        assert not controller._operation['launched']
        finish(worker)
    operation(controller, pending, 'cancelled')
    assert controller.status()['state'] == 'paused'
    assert controller.status()['config_version'] == 1
    assert controller.registry.get('first').config['params']['value'] == 1
    assert controller.status()['queue_remaining'] == controller.status()['consumed'] == 0
    assert controller._worker is worker and worker.alive


def test_editor_open_invalidates_pause_result_already_waiting_to_be_collected(setup_controller):
    controller, _, _ = setup_controller
    worker = ready(controller)
    operation(controller, controller.submit('resume'))
    until(lambda: len(worker.requests) == 1)
    with controller._lock:
        finish(worker)
        pending = controller.manage_policy('open')
    result = operation(controller, pending)
    until(lambda: not controller.status()['in_flight'])
    assert controller.status()['state'] == 'paused'
    assert controller._edit_active and result['result']['token'] == controller._edit_serial
    assert not any('task complete' in event['message'] for event in controller.read_events()['events'])
    assert controller._worker is worker and worker.alive


@pytest.mark.parametrize('scheduling', ['sync', 'async'])
def test_real_native_chain_pauses_only_after_final_cell_and_frees_lease(native_controller, monkeypatch, scheduling):
    controller, children, root = native_controller
    events = root / 'calls'
    gate = root / 'finish-chain'
    source = fr"""
import json, time
from pathlib import Path
from rc_policy_sdk import BasePolicy, PauseRequest
class Policy(BasePolicy):
    def initialize(self, config, *, services):
        super().initialize(config, services=services)
        self.calls = 0
    def step(self, state, action_chunk, images, *, call):
        self.calls += 1
        config = self.policy_config
        with open({str(events)!r}, 'a') as stream:
            stream.write(json.dumps([config['id'], self.calls]) + '\n')
        control = PauseRequest('native complete') if config['id'] == 'a-0' and self.calls == 1 else None
        if config['id'] == 'b':
            while not Path({str(gate)!r}).exists():
                assert images['head'].shape[0] > 0
                time.sleep(.005)
        return self.make_result([[.9] * 14], control=control)
    def reset(self): self.calls = 0
    def test(self): return self.calls
    def change(self, value): return {{'params.value': value}}
"""
    for identity in ('a', 'b'):
        (root / 'policy' / identity / 'main.py').write_text(source)
        (root / 'policy' / identity / 'main.py').with_name("compose.yaml").write_text("services:\n  policy:\n    image: fixture:local\n")
        config = copy.deepcopy(controller.registry.get(identity).config)
        config['execution']['mode'] = scheduling
        controller.registry.commit(identity, config)
        controller.registry.save(identity)
    token = operation(controller, controller.manage_policy('open'))['result']['token']
    operation(controller, controller.manage_policy('apply', ['a', 'b', 'a'], token=token))
    worker = controller._worker
    accepted = []
    accept = controller.buffer.accept
    monkeypatch.setattr(controller.buffer, 'accept', lambda *args: (accepted.append(args), accept(*args))[1])
    operation(controller, controller.submit('resume'))
    try:
        until(lambda: events.exists() and '["b", 1]' in events.read_text())
        assert controller.status()['state'] == 'running'
        with controller._lock:
            lease = controller._inflight['lease']
            assert not lease._released
        gate.touch()
        until(lambda: controller.status()['state'] == 'paused')
        assert events.read_text().splitlines() == ['["a-0", 1]', '["b", 1]', '["a-1", 1]']
        assert accepted == [] and controller.status()['consumed'] == 0
        assert lease._released
        assert controller._worker is worker and worker.alive
        assert len([child for child in children if child.alive]) == 3
        assert any('native complete' in event['message'] and 'a' in event['message'] and 'cell 1' in event['message']
                   for event in controller.read_events()['events'])
    finally:
        gate.touch()
