"""百工标准网关替身；只传观测和动作，不连接设备。"""
from contextlib import contextmanager
import importlib.util
import json
import sys
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

import numpy as np
import pytest

from config_helpers import read_config
from rc_policy_sdk.actions import ActionChunk
from rc_policy_sdk.transitions import TrajectoryAddTransition

pytest.importorskip('websockets.sync.server')
pytest.importorskip('msgpack')
pytest.importorskip('PIL')
pytestmark = pytest.mark.skipif(sys.version_info < (3, 11), reason='Sage policy runs in Python 3.11')
from internvla_maas_reference import packb, unpackb


ROOT = Path(__file__).resolve().parents[1]
MACHINES = [('sage_maas', 'arx_acone', -3.4), ('sage_maas_lift2', 'arx_lift2', 4.9)]
ROLES = {'front': [4, 6], 'wrist_left': [6, 3], 'wrist_right': [3, 4]}


@contextmanager
def gateway(*, split=True, respond=None, hello_patch=None):
    from websockets.sync.server import serve
    from websockets.exceptions import ConnectionClosed

    fields = ['joint_pos', 'gripper'] if split else ['joint_pos']
    seen = SimpleNamespace(hellos=[], requests=[], paths=[])
    def handler(socket):
        assert socket.request.headers['Authorization'] == 'Api-Key fixture-key'
        seen.paths.append(socket.request.path)
        hello = dict(type='server_hello', protocol='maas-robot/1', model='route-fixture',
                     requires=dict(images=ROLES, state=fields),
                     provides=dict(space='joint_pos', fields=fields, horizon=6, control_hz=30))
        try:
            socket.send(packb(hello | (hello_patch or {})))
            seen.hellos.append(unpackb(socket.recv()))
            socket.send(packb(dict(type='ready', session_id='session', revision='r1')))
            for raw in socket:
                req = unpackb(raw)
                seen.requests.append(req)
                if req['type'] == 'reset':
                    socket.send(packb({'type': 'ok'}))
                    continue
                reply = dict(type='actions', seq=req['seq'], t_obs=req['t'], space='joint_pos',
                             mode='absolute', control_hz=30,
                             actions={key: np.tile(a, (6, 1)) for key, a in req['state'].items()})
                socket.send(packb(respond(req, reply) if respond else reply))
        except ConnectionClosed:
            pass

    with serve(handler, '127.0.0.1', 0, close_timeout=.5) as listener:
        seen.url = f'http://127.0.0.1:{listener.socket.getsockname()[1]}/gateway'
        thread = Thread(target=listener.serve_forever)
        thread.start()
        try:
            yield seen
        finally:
            listener.shutdown()
            thread.join(3)


def entry_config(tmp_path, source, url):
    root = ROOT / 'policy' / source
    assert (root / 'main.py').is_file(), f'missing policy entry for {source}'
    spec = importlib.util.spec_from_file_location(source, root / 'main.py')
    entry = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(entry)
    config = read_config(root / 'policy.yaml.example')
    service = json.loads((root / 'model.json.example').read_text())
    service.update(gateway=url, model='route-fixture', api_key='fixture-key', robot_id='unit-{instance}')
    path = tmp_path / f'{source}.json'
    path.write_text(json.dumps(service))
    config['params']['model_config_path'] = str(path)
    return entry, config


def observation(opened):
    q = np.arange(14, dtype='f') / 8
    q[[6, 13]] = [opened / 2, opened]
    images = {key: np.full((8, 10, 3), n, np.uint8)
              for n, key in enumerate(('head', 'left_wrist', 'right_wrist'), 1)}
    return {'qpos': q}, images


def tick(count=0, defer=False):
    return SimpleNamespace(consumed_actions=count, control_epoch=1, config_version=1,
                           defer_action_transition=defer)


@pytest.mark.parametrize('source,embodiment,opened', MACHINES)
@pytest.mark.parametrize('split', [False, True])
def test_gateway_round_trip(tmp_path, source, embodiment, opened, split):
    with gateway(split=split) as remote:
        entry, config = entry_config(tmp_path, source, remote.url)
        ctx = entry.initialize(config, runtime=tick())
        try:
            state, images = observation(opened)
            out = entry.policy(ctx, state, [], images, config, runtime=tick())
            np.testing.assert_allclose(out, np.tile(state['qpos'], (6, 1)))
            hello, = remote.hellos
            assert hello['embodiment'] == embodiment and hello['dof'] == (12 if split else 14)
            assert hello['robot_id'] == f'unit-{source}'
            assert remote.paths[0].startswith('/gateway/v1/robot/route-fixture/act?')
            obs, = remote.requests
            assert obs['instruction'] == config['params']['task']
            assert {k: list(v.shape[:2]) for k, v in obs['images'].items()} == ROLES
            for i, role in enumerate(ROLES, 1):
                assert obs['images'][role].max() == i
            if split:
                np.testing.assert_allclose(obs['state']['gripper'], [.5, 1])
                np.testing.assert_equal(obs['state']['joint_pos'], np.delete(state['qpos'], [6, 13]))
        finally:
            entry.release(ctx)


@pytest.mark.parametrize('defer', [False, True])
@pytest.mark.parametrize('mode', ['tail', 'close'])
def test_threshold_and_a2_fusion(tmp_path, defer, mode):
    with gateway() as remote:
        entry, config = entry_config(tmp_path, 'sage_maas', remote.url)
        config['params'].update(pipelined=True, replan_every_actions=3, trunk_mode=mode)
        ctx = entry.initialize(config, runtime=tick())
        try:
            state, images = observation(-3.4)
            old = np.arange(56, dtype='f').reshape(4, 14) / 20
            cached = entry.policy(ctx, state, old, images, config, runtime=tick(1, defer))
            np.testing.assert_equal(cached, old)
            assert not remote.requests
            out = entry.policy(ctx, state, old[1:], images, config, runtime=tick(2, defer))
            new = np.tile(state['qpos'], (6, 1))
            blend = TrajectoryAddTransition(trunk_mode=mode, exponential_factor=5)
            if defer:
                assert isinstance(out, ActionChunk)
                np.testing.assert_allclose(out.actions, new)
                assert out.transition.settings() == blend.settings()
            else:
                np.testing.assert_allclose(out, blend.apply(old[1:], new))
            assert len(remote.requests) == 1
        finally:
            entry.release(ctx)


def test_short_block_is_consumed_before_replanning(tmp_path):
    def short_reply(request, reply):
        reply['actions'] = {k: v[:2] for k, v in reply['actions'].items()}
        return reply

    with gateway(respond=short_reply) as remote:
        entry, config = entry_config(tmp_path, 'sage_maas', remote.url)
        config['params']['replan_every_actions'] = 3
        ctx = entry.initialize(config, runtime=tick())
        try:
            state, images = observation(-3.4)
            block = entry.policy(ctx, state, [], images, config, runtime=tick())
            out = entry.policy(ctx, state, block[1:], images, config, runtime=tick(1))
            np.testing.assert_equal(out, block[1:])
            assert len(remote.requests) == 1
            entry.policy(ctx, state, [], images, config, runtime=tick(2))
            assert len(remote.requests) == 2
        finally:
            entry.release(ctx)


@pytest.mark.parametrize('corrupt', ['seq', 't_obs', 'control_hz', 'nan', 'width', 'gripper'])
def test_bad_reply_fails_without_replay(tmp_path, corrupt):
    def broken(request, reply):
        if corrupt in ('seq', 't_obs', 'control_hz'):
            reply[corrupt] += 1
        elif corrupt == 'nan':
            reply['actions']['joint_pos'][0, 0] = np.nan
        elif corrupt == 'width':
            reply['actions']['joint_pos'] = np.zeros((6, 14), np.float32)
        else:
            reply['actions']['gripper'][2, 1] = 1.1
        return reply

    with gateway(respond=broken) as remote:
        entry, config = entry_config(tmp_path, 'sage_maas', remote.url)
        ctx = entry.initialize(config, runtime=tick())
        try:
            state, images = observation(-3.4)
            with pytest.raises(RuntimeError):
                entry.policy(ctx, state, [], images, config, runtime=tick())
            with pytest.raises(RuntimeError):
                entry.resume_context(ctx)
            assert len(remote.requests) == 1
        finally:
            entry.release(ctx)


def test_stop_and_reset_are_episode_boundaries(tmp_path):
    stopped = False
    def stop_once(req, reply):
        nonlocal stopped
        if not stopped:
            stopped = True
            return {'type': 'stop', 'reason': 'operator stop'}
        return reply

    with gateway(respond=stop_once) as remote:
        entry, config = entry_config(tmp_path, 'sage_maas', remote.url)
        ctx = entry.initialize(config, runtime=tick())
        try:
            state, images = observation(-3.4)
            endings = []
            rt = tick()
            rt.finish = lambda reason, *, outcome: endings.append((reason, outcome))
            held = entry.policy(ctx, state, [], images, config, runtime=rt)
            assert endings == [('operator stop', 'terminated')]
            np.testing.assert_equal(held, [state['qpos']])
            assert entry.monitor(ctx)['context_state'] == 'stopped'
            entry.resume_context(ctx)
            first = entry.policy(ctx, state, [], images, config, runtime=rt)
            config['params']['task'] = 'new instruction'
            entry.policy(ctx, state, first, images, config, runtime=rt)
            assert [req['type'] for req in remote.requests] == ['obs', 'obs', 'reset', 'obs']
            obs = [req for req in remote.requests if req['type'] == 'obs']
            assert len({req['episode_id'] for req in obs}) == 3
            assert obs[-1]['instruction'] == 'new instruction'
        finally:
            entry.release(ctx)


def test_worker_defers_fusion_until_publication_and_releases_shared_images(tmp_path):
    from threading import Event
    from host_helpers import LocalPolicyProcess
    from internvla_maas_helpers import wait
    from rc_policy_sdk.actions import normalize_result
    from rc_policy_sdk.images import ImagePool
    from robot_control.buffer import ActionBuffer

    waiting, proceed = Event(), Event()
    def delayed(req, reply):
        waiting.set()
        assert proceed.wait(5)
        return reply

    with gateway(respond=delayed) as remote:
        source = 'sage_maas_lift2'
        _, config = entry_config(tmp_path, source, remote.url)
        config['id'] = source + '-1'
        config['params'].update(pipelined=True, replan_every_actions=2)
        config['execution']['mode'] = 'async'
        worker = LocalPolicyProcess(ROOT / 'policy' / source, config, init_timeout_s=8, inference_timeout_s=6)
        state, frames = observation(4.9)
        buffer = ActionBuffer()
        old = np.arange(56, dtype='f').reshape(4, 14) / 10
        buffer.install(old)
        pool = ImagePool(cameras=tuple(frames))
        lease = None
        try:
            worker.start()
            for name, frame in frames.items():
                pool.publish(name, frame, 1.)
            lease = pool.acquire()
            token = buffer.begin_request()
            worker.submit(dict(request_id=1, generation=1, config_version=1,
                               state={'qpos': state['qpos'].tolist()}, images=lease.descriptors,
                               action_chunk=buffer.remaining_payload(),
                               runtime={'control_epoch': 1, 'consumed_actions': 0, 'defer_action_transition': True}))
            assert waiting.wait(4)
            buffer.confirm(buffer.reserve())
            reserved = buffer.reserve()
            buffer.pin_current()
            proceed.set()
            reply = wait(worker.poll, timeout=6)
            assert reply['type'] == 'result' and reply['images_released'], reply
            lease.release()
            lease = None
            value = normalize_result(reply, 'qpos')
            assert value.transition.trunk_mode == 'tail'
            assert buffer.accept(token, value)
            expected = value.transition.apply(old[3:], np.tile(state['qpos'], (6, 1)), preserve_first=True)
            np.testing.assert_allclose(buffer.remaining(), np.vstack((old[1:3], expected)))
            assert buffer.confirm(reserved)
            buffer.invalidate()
            assert not buffer.accept(token, value)
            assert remote.hellos[0]['robot_id'] == 'unit-sage_maas_lift2-1'
        finally:
            proceed.set()
            worker.close()
            if lease is not None and worker.cleanup_confirmed:
                lease.release()
            pool.close()


@pytest.mark.parametrize('source,embodiment,opened', MACHINES)
def test_templates_bootstrap_and_select(tmp_path, monkeypatch, source, embodiment, opened):
    import shutil
    monkeypatch.syspath_prepend(str(ROOT / 'scripts'))
    from config_files import configuration_updates, write_updates
    from config_validation import validate_documents
    from setup_project import select_policies
    from test_scope import suite

    folder = tmp_path / 'policy' / source
    folder.mkdir(parents=True)
    for name in ('main.py', 'model.json.example', 'policy.yaml.example', 'compose.yaml'):
        shutil.copy(ROOT / 'policy' / source / name, folder / name)
    changes, docs = configuration_updates(tmp_path)
    validate_documents(docs)
    write_updates(tmp_path, changes)
    assert select_policies(tmp_path, [source]) == [source]
    assert 'tests/test_sage_maas.py' in suite({source}, False)
    assert (folder / 'model.json').stat().st_mode & 0o777 == 0o600
    assert json.loads((folder / 'model.json').read_text())['api_key'] == ''
    compose = read_config(folder / 'compose.yaml')['services']['policy']
    assert compose['build']['target'] == 'runtime'
    assert (folder / compose['build']['context']).resolve() == tmp_path
    mounts = {v['target']: v for v in compose['volumes']}
    for directory in json.loads(compose['environment']['RC_SOURCE_MODULES']).values():
        assert mounts[directory]['read_only']
        assert (ROOT / directory.removeprefix('/workspace/')).is_dir()


def test_config_changes_are_staged_and_scoped(tmp_path):
    import copy
    with gateway() as remote:
        entry, config = entry_config(tmp_path, 'sage_maas', remote.url)
        ctx = entry.initialize(config, runtime=tick())
        try:
            candidate = copy.deepcopy(config)
            effects = []
            entry.configure(ctx, candidate, 'params.pipelined', 'true', effects.append)
            assert candidate['params']['pipelined'] and not config['params']['pipelined'] and not effects
            entry.configure(ctx, candidate, 'params.replan_every_actions', '6', effects.append)
            assert effects == ['reset']
            with pytest.raises(ValueError):
                entry.configure(ctx, candidate, 'params.replan_every_actions', '7', effects.append)
            assert candidate['params']['replan_every_actions'] == 6
            entry.configure(ctx, candidate, 'params.model_config_path', config['params']['model_config_path'], effects.append)
            assert effects == ['reset', 'reinitialize']
            assert not remote.requests and len(remote.hellos) == 1
        finally:
            entry.release(ctx)


@pytest.mark.parametrize('patch', [
    {'provides': dict(space='eef_pose', fields=['joint_pos', 'gripper'], horizon=6, control_hz=30)},
    {'provides': dict(space='joint_pos', fields=['joint_pos', 'gripper'], horizon=6, control_hz=20)},
    {'requires': dict(images=ROLES, state=['joint_pos', 'gripper'], sensors={'wrist_ft': ['force']})},
])
def test_incompatible_route_is_rejected_during_initialize(tmp_path, patch):
    with gateway(hello_patch=patch) as remote:
        entry, config = entry_config(tmp_path, 'sage_maas_lift2', remote.url)
        with pytest.raises(RuntimeError, match='A2'):
            entry.initialize(config, runtime=tick())
        assert not remote.requests


def test_timed_out_prediction_never_installs_or_retries(tmp_path):
    from threading import Event
    delayed = Event()
    def late_reply(req, reply):
        delayed.wait(2)
        return reply

    with gateway(respond=late_reply) as remote:
        entry, config = entry_config(tmp_path, 'sage_maas', remote.url)
        config['params']['inference_timeout_s'] = .12
        ctx = entry.initialize(config, runtime=tick())
        try:
            state, images = observation(-3.4)
            with pytest.raises(RuntimeError, match='timeout'):
                entry.policy(ctx, state, [], images, config, runtime=tick())
            delayed.set()
            with pytest.raises(RuntimeError):
                entry.reset_context(ctx)
            assert len(remote.requests) == 1
        finally:
            delayed.set()
            entry.release(ctx)
