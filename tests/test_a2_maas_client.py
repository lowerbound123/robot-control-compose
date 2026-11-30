import copy
import io
from pathlib import Path
import time
from types import SimpleNamespace

import numpy as np
import pytest

from rc_a2_maas.configuration import configure, validate_config
from rc_a2_maas.protocol import monitor_values, decode_actions, validate_ready
from rc_a2_maas.runtime import RemotePolicy
from rc_policy_sdk.configuration import apply_candidate
from config_helpers import read_config

SOURCE = Path(__file__).resolve().parents[1] / 'policy/a2_maas'
Image = pytest.importorskip('PIL.Image')


def manifest(**params):
    cfg = read_config(SOURCE / 'policy.yaml.example')
    cfg['params'].update(params)
    return cfg


def runtime(n, defer=False):
    return SimpleNamespace(consumed_actions=n, control_epoch=1, config_version=1,
                           defer_action_transition=defer)


def frames(value):
    return {name: np.full((9, 11, 3), value, dtype=np.uint8)
            for name in ('head', 'left_wrist', 'right_wrist')}


class Session:
    def __init__(self):
        self.slot_count, self.slot_stride = 2, 2
        self.generation = self.seq = 0
        self.calls = []
        self.closed = False
        self.gate = None

    def predict(self, request, deadline):
        self.calls.append(request)
        self.seq += 1
        if self.gate:
            self.gate.wait(1.)
        actions = np.zeros((50, 14), np.float32)
        actions[:, 6] = 2.49
        actions[:, 13] = 2.5
        return actions, dict(server_inference_ms=2., subtask='pick', language_refresh_error='',
                             language_refresh_pending=1, language_refresh_completed=1)

    def lifecycle(self, op, deadline):
        self.generation += 1
        self.seq += 1
        self.calls.append(op)

    def close(self):
        self.closed = True


def step(policy, n, old=(), **kwargs):
    return policy.step({'qpos': np.arange(14)}, old, frames(n), runtime(n, **kwargs))


@pytest.mark.parametrize('robot,y', [('arx_acone', (.04, .04)), ('arx_lift2', (0., 4.9))])
def test_model_grippers_and_threshold(robot, y):
    session = Session()
    policy = RemotePolicy(manifest(robot_type=robot), session=session)
    result = step(policy, 0)
    np.testing.assert_allclose(result[:, [6, 13]], np.broadcast_to(y, (50, 2)))
    np.testing.assert_array_equal(step(policy, 1, result[:26]), result[:26])
    assert len(session.calls) == 1
    step(policy, 2, result[:25])
    assert len(session.calls) == 2


def test_selected_jpeg_indices_and_lifecycle():
    session = Session()
    policy = RemotePolicy(manifest(), session=session)
    step(policy, 10)
    policy.observe(frames(11), runtime(11))
    borrowed = frames(22)
    policy.observe(borrowed, runtime(13))
    borrowed['head'].fill(244)
    policy.observe(frames(44), runtime(14))
    step(policy, 14)
    selected = session.calls[-1]['history']
    assert [item['index'] for item in selected] == [0, 2]
    assert [Image.open(io.BytesIO(item['jpeg'])).getpixel((0, 0))[0] for item in selected] == [11, 22]
    assert Image.open(io.BytesIO(session.calls[-1]['images']['head'])).size == (11, 9)
    policy.resume()
    assert policy.monitor()['subtask'] == 'pick'
    step(policy, 14)
    assert [item['index'] for item in session.calls[-1]['history']] == [0, 2]
    policy.reset()
    step(policy, 15)
    assert session.calls[-1]['history'] == []
    policy.close()
    assert session.closed


def test_observe_and_monitor_can_overtake_predict():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    session = Session()
    policy = RemotePolicy(manifest(), session=session)
    step(policy, 10)
    policy.observe(frames(18), runtime(12))
    policy.observe(frames(22), runtime(14))
    session.gate = Event()
    started = Event()
    predict = session.predict

    def slow(request, deadline):
        started.set()
        return predict(request, deadline)

    session.predict = slow
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(step, policy, 13)
        assert started.wait(timeout=1.)
        policy.observe(frames(26), runtime(17))
        assert policy.monitor()['history_tick'] == 7
        assert policy.monitor()['pending'] == 1
        assert not future.done()
        session.gate.set()
        future.result(timeout=2.)
    # The request was already one consumption behind before predict started.
    assert [item['index'] for item in session.calls[-1]['history']] == [1]
    assert policy.monitor()['pending'] == 0


@pytest.mark.parametrize('mode', ['tail', 'close'])
def test_deferred_and_immediate_transition(mode):
    from rc_policy_sdk.actions import ActionChunk
    policy = RemotePolicy(manifest(pipelined=True, trunk_mode=mode, gripper_upper_value='+0.5'), session=Session())
    old = np.arange(4 * 14, dtype=np.float32).reshape(4, 14)
    deferred = step(policy, 0, old, defer=True)
    assert isinstance(deferred, ActionChunk)
    assert deferred.transition.trunk_mode == mode
    np.testing.assert_allclose(deferred.actions[:, 6], 2.99)
    np.testing.assert_allclose(deferred.actions[:, 13], 3.)
    np.testing.assert_allclose(step(policy, 1, old), deferred.transition.apply(old, deferred.actions))


def test_late_response_fails_and_requires_cold_retry():
    policy = RemotePolicy(manifest(inference_timeout_s=.01), session=Session())
    predict = policy.session.predict

    def late(request, deadline):
        time.sleep(.025)
        return predict(request, deadline)

    policy.session.predict = late
    with pytest.raises(TimeoutError):
        step(policy, 0)
    with pytest.raises(RuntimeError, match='failed'):
        step(policy, 1)
    with pytest.raises(RuntimeError, match='failed'):
        policy.reset()
    assert len(policy.session.calls) == 1 and policy.session.closed
    assert policy.monitor()['context_state'] == 'failed'


def test_prepare_config_is_pure_and_save_uses_the_source_manifest(tmp_path):
    import importlib.util
    import shutil
    from rc_policy_sdk.catalog import validate_policy
    from robot_control.yaml_config import render_yaml_config

    config = manifest()
    validate_policy(config, 'a2_maas')
    session = Session()
    policy = RemotePolicy(config, session=session)

    for key, text, effect in [('params.robot_type', 'arx_lift2', 'reinitialize'),
                              ('params.service_url', 'ws://another:8765/v1/a2', 'reinitialize'),
                              ('params.task', "'new instruction'", 'reset'),
                              ('params.jpeg_quality', '91', 'reset'),
                              ('params.pipelined', 'true', None),
                              ('params.gripper_upper_value', '"+0.5"', None)]:
        proposal, effects = copy.deepcopy(config), []
        configure(policy, proposal, key, text, effects.append)
        assert proposal != config
        assert effects == ([effect] if effect else [])
        assert not session.calls
        apply_candidate(config, proposal)
    folder = tmp_path / 'policy/a2_maas'
    folder.mkdir(parents=True)
    template = folder / 'policy.yaml.example'
    shutil.copyfile(SOURCE / template.name, template)
    saved = folder / 'policy.yaml'
    saved.write_bytes(render_yaml_config(saved, config, template=template))
    assert read_config(saved) == config
    spec = importlib.util.spec_from_file_location('_a2_config_files', SOURCE.parents[1] / 'scripts/config_files.py')
    setup = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(setup)
    changes, documents = setup.configuration_updates(tmp_path)
    assert not changes and documents['policy/a2_maas/policy.yaml'] == config
    configure(policy, config, 'params.gripper_upper_value', 'auto', lambda _: None)
    assert 'gripper_upper_value' not in config['params']


@pytest.mark.parametrize('key,value', [('robot_type', 'A3'), ('service_url', 'https://abc/v1/a2'),
                                       ('jpeg_quality', True), ('replan_every_actions', 51),
                                       ('gripper_upper_value', '0.5'), ('inference_timeout_s', float('nan')),
                                       ('pipelined', 1), ('trunk_mode', 'now')])
def test_invalid_manifest_params(key, value):
    with pytest.raises(ValueError):
        validate_config(manifest(**{key: value}))


def test_binary_wire_rejects_wrong_shapes_values_and_metadata():
    good = dict(type='ready', protocol='a2-maas/1', robot_type='arx_acone', generation=0,
                action_space='absolute_qpos', chunk_size=50, action_dim=14, history_slot_count=2, history_slot_stride=2)
    assert validate_ready(good, 'arx_acone') == (2, 2)
    for changes in [dict(generation=False), dict(robot_type='arx_lift2'), dict(history_slot_count=0),
                    dict(history_slot_stride=True), dict(action_space='delta')]:
        with pytest.raises(ValueError):
            validate_ready(good | changes, 'arx_acone')
    values = np.arange(700, dtype='<f4').reshape(50, 14)
    np.testing.assert_array_equal(decode_actions(values.tobytes()), values)
    with pytest.raises(ValueError):
        decode_actions(values[:-1].tobytes())
    values[7, 4] = np.nan
    with pytest.raises(ValueError):
        decode_actions(values.tobytes())
    with pytest.raises(ValueError):
        monitor_values({'subtask': 'bad'})


def test_ws_generation_and_request_order_with_real_msgpack(monkeypatch):
    from rc_a2_maas.protocol import response_map
    client = pytest.importorskip('websockets.asyncio.client')
    msgpack = pytest.importorskip('msgpack')

    received = []
    class Wire:
        closed = False
        async def send(self, raw):
            request = response_map(raw)
            received.append(request)
        async def recv(self):
            request = received[-1]
            if request['type'] == 'hello':
                reply = dict(request, type='ready', generation=0, action_space='absolute_qpos',
                             chunk_size=50, action_dim=14, history_slot_count=2, history_slot_stride=2)
            else:
                reply = dict(type='ack', op=request['type'], generation=request['generation'], seq=request['seq'])
                if request['type'] == 'predict':
                    reply.update(type='actions', actions=np.zeros((50, 14), '<f4').tobytes(),
                                 monitor=dict(server_inference_ms=.5, language_refresh_pending=0,
                                              language_refresh_completed=0, language_refresh_error='', subtask=''))
                if request['seq'] == 5:
                    reply['generation'] -= 1
            return msgpack.packb(reply, use_bin_type=True)
        async def close(self):
            self.closed = True

    wire = Wire()
    async def connect(*args, **kwargs):
        return wire
    monkeypatch.setattr(client, 'connect', connect)
    policy = RemotePolicy(manifest())
    try:
        step(policy, 0)
        assert 0 < policy.monitor()['request_roundtrip_ms'] <= policy.monitor()['predict_ms']
        policy.reset()
        policy.resume()
        step(policy, 1)
        with pytest.raises(ValueError, match='generation'):
            step(policy, 2)
        assert wire.closed and policy.monitor()['context_state'] == 'failed'
        assert [(r['type'], r.get('generation'), r.get('seq')) for r in received] == [
            ('hello', None, None), ('predict', 0, 1), ('reset', 1, 2), ('resume', 2, 3),
            ('predict', 2, 4), ('predict', 2, 5)]
    finally:
        policy.close()


def test_waiting_for_a_socket_reply_has_a_deadline_and_cancels_reader(monkeypatch):
    import asyncio
    import threading

    from rc_a2_maas.protocol import response_map
    client = pytest.importorskip('websockets.asyncio.client')
    msgpack = pytest.importorskip('msgpack')
    sent = []
    cancelled = threading.Event()

    class SilentPeer:
        async def send(self, raw):
            sent.append(response_map(raw)['type'])

        async def recv(self):
            if sent[-1] == 'hello':
                return msgpack.packb(dict(type='ready', protocol='a2-maas/1', robot_type='arx_acone',
                                         generation=0, action_space='absolute_qpos', chunk_size=50, action_dim=14,
                                         history_slot_count=2, history_slot_stride=2), use_bin_type=True)
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        async def close(self):
            pass

    async def connect(*args, **kwargs):
        return SilentPeer()

    monkeypatch.setattr(client, 'connect', connect)
    policy = RemotePolicy(manifest(inference_timeout_s=.1))
    try:
        with pytest.raises(TimeoutError):
            step(policy, 0)
        assert cancelled.is_set()
        assert sent == ['hello', 'predict']
        assert not policy.session._thread.is_alive()
    finally:
        policy.close()


def test_reset_discards_previous_quality_and_task_even_when_no_old_actions():
    policy = RemotePolicy(manifest(), session=Session())
    step(policy, 0)
    policy.observe(frames(123), runtime(3))
    assert len(policy.history.frames) == 1
    assert isinstance(policy.history.frames[0][-1], bytes)
    policy.config['params']['task'] = 'new task'
    step(policy, 3, np.zeros((30, 14), np.float32))
    assert policy.session.calls[-2] == 'reset'
    assert policy.session.calls[-1]['history'] == []
    assert policy.session.calls[-1]['task'] == 'new task'
    assert policy.monitor()['generation'] == 1


def test_jpeg_budget_is_checked_before_repeated_history_is_materialized(monkeypatch):
    from rc_a2_maas import runtime as module
    monkeypatch.setattr(module, 'MAX_BYTES', 900)
    history = module.HeadHistory(2**40, 1)
    history.update(frames(1), runtime(0), True, 85)
    history.update(frames(1), runtime(2**40), True, 85)
    assert len(history.frames) == 1
    with pytest.raises(ValueError, match='exceeds'):
        history.snapshot(2**40)
