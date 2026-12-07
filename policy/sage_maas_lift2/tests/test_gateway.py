from direct_helpers import initialize_policy, step_actions, policy_call, policy_images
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

from rc_policy_sdk.testing import example_config
from rc_policy_sdk.actions import ActionChunk
from rc_policy_sdk.monitor import normalize_snapshot
from rc_policy_sdk.transitions import TrajectoryAddTransition

pytest.importorskip('websockets.sync.server')
pytest.importorskip('msgpack')
pytest.importorskip('PIL')
pytestmark = pytest.mark.skipif(sys.version_info < (3, 11), reason='Sage policy runs in Python 3.11')
from reference_codec import packb, unpackb


ROOT = Path(__file__).resolve().parents[1]
MACHINES = [('sage_maas_lift2', 'arx_lift2', 4.9)]
ROLES = {'front': [4, 6], 'wrist_left': [6, 3], 'wrist_right': [3, 4]}


@contextmanager
def gateway(*, split=True, respond=None, hello_patch=None, max_size=2**20):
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
            robot = unpackb(socket.recv())
            seen.hellos.append(robot)
            socket.send(packb(dict(type='ready', session_id='session', revision='r1')))
            for raw in socket:
                req = unpackb(raw)
                seen.requests.append(req)
                if req['type'] == 'reset':
                    socket.send(packb({'type': 'ok'}))
                    continue
                if split and req['state']['gripper'].shape != (robot.get('field_dims', {}).get('gripper'),):
                    socket.send(packb(dict(type='error', code='bad_obs', message='observation does not match the handshake',
                                           problems=['state.gripper shape differs from robot_hello.field_dims.gripper'])))
                    continue
                reply = dict(type='actions', seq=req['seq'], t_obs=req['t'], space='joint_pos',
                             mode='absolute', control_hz=30,
                             actions={key: np.tile(a, (6, 1)) for key, a in req['state'].items()})
                socket.send(packb(respond(req, reply) if respond else reply))
        except ConnectionClosed:
            pass

    with serve(handler, '127.0.0.1', 0, close_timeout=.5, max_size=max_size) as listener:
        seen.url = f'http://127.0.0.1:{listener.socket.getsockname()[1]}/gateway'
        thread = Thread(target=listener.serve_forever)
        thread.start()
        try:
            yield seen
        finally:
            listener.shutdown()
            thread.join(3)


def entry_config(tmp_path, source, url):
    root = ROOT
    assert (root / 'main.py').is_file(), f'missing policy entry for {source}'
    spec = importlib.util.spec_from_file_location(source, root / 'main.py')
    entry = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(entry)
    config = example_config(root)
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
        ctx = initialize_policy(entry.Policy(), config, source_id=config['id'])
        try:
            state, images = observation(opened)
            out = step_actions(ctx, state, [], images, tick())
            snapshot = normalize_snapshot(ctx.monitor())
            assert snapshot['pipelined'] == 0
            assert snapshot['request_count'] == snapshot['inference_count'] == snapshot['resize_samples'] == 1
            assert snapshot['last_source_image_bytes'] == sum(frame.nbytes for frame in images.values())
            assert snapshot['last_image_bytes'] == sum(h * w * 3 for h, w in ROLES.values())
            assert snapshot['last_server_ms'] == '—' and snapshot['failed_requests'] == 0
            np.testing.assert_allclose(out, np.tile(state['qpos'], (6, 1)))
            hello, = remote.hellos
            assert hello['protocol'] == 'maas-robot/1'
            assert hello.get('action_fields', []) == (['gripper'] if split else [])
            assert hello.get('field_dims', {}) == ({'gripper': 2} if split else {})
            assert hello['embodiment'] == embodiment and hello['dof'] == (12 if split else 14)
            assert hello['robot_id'] == f'unit-{source}'
            assert remote.paths[0].startswith('/gateway/v1/robot/route-fixture/act?')
            obs, = remote.requests
            assert not ctx.wants_observations()
            assert 'image_history' not in obs
            assert obs['instruction'] == config['params']['task']
            assert {k: list(v.shape[:2]) for k, v in obs['images'].items()} == ROLES
            for i, role in enumerate(ROLES, 1):
                assert obs['images'][role].max() == i
            if split:
                np.testing.assert_allclose(obs['state']['gripper'], [.5, 1])
                np.testing.assert_equal(obs['state']['joint_pos'], np.delete(state['qpos'], [6, 13]))
            step_actions(ctx, state, out, images, tick())
            ctx.reset()
            assert normalize_snapshot(ctx.monitor())['request_count'] == 1
            assert [req['type'] for req in remote.requests] == ['obs', 'reset']
        finally:
            ctx.close() if ctx is not None else None
