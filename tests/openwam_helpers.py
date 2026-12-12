"""OpenWAM mock peer, input data and injectable policy setup."""
import importlib.util
import json
from contextlib import contextmanager
from pathlib import Path
from queue import Empty, Queue
from threading import Event, Thread
from types import SimpleNamespace

import numpy as np
import pytest
from config_helpers import read_config
from policy_v2_helpers import initialize_policy, step_actions
from source_helpers import policy_case

ROOT = Path(__file__).resolve().parents[1]


SOURCES = (policy_case('openwam_maas_acone'), policy_case('openwam_maas_lift2'))


CAMERAS = ('head', 'left_wrist', 'right_wrist')


PONG = dict(type='pong', protocol_version=2, representation='qpos', action_representation='chunk_delta',
            action_horizon=32, gripper_indices=[6, 13], multiview=True)


def entry(source):
    path = ROOT / 'policy' / source / 'main.py'
    spec = importlib.util.spec_from_file_location(source, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def manifest(source):
    return read_config(ROOT / 'policy' / source / 'policy.yaml.example')


def frames():
    return {name: np.arange(i * 4 * 3, dtype=np.uint8).reshape(i, 4, 3) + i
            for i, name in enumerate(CAMERAS, 2)}


def response(offset=0):
    actions = np.arange(32, dtype=np.float32)[:, None] + np.ones((32, 14), np.float32) * offset
    actions[:3, 6] = [-1.8, -1.7, -1.6]
    actions[:3, 13] = [2.4, 2.5, 2.6]
    return dict(type='action_chunk', horizon=32, actions=actions.tolist())


@contextmanager
def peer(pong=None):
    pytest.importorskip('websockets.sync.server')
    from websockets.exceptions import ConnectionClosed
    from websockets.sync.server import serve
    messages, replies = Queue(), Queue()
    gate = Event()
    def handle(socket):
        try:
            for raw in socket:
                message = json.loads(raw)
                messages.put((socket.id, message))
                if message['type'] == 'ping':
                    reply = PONG if pong is None else pong
                else:
                    try:
                        reply = replies.get_nowait()
                    except Empty:
                        reply = response()
                    if reply == 'wait':
                        gate.wait(5)
                        reply = response(100)
                    if reply == 'disconnect':
                        socket.close()
                        return
                socket.send(json.dumps(reply))
        except ConnectionClosed:
            pass
    with serve(handle, '127.0.0.1', 0, compression=None, close_timeout=.2) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            yield SimpleNamespace(url=f'ws://127.0.0.1:{server.socket.getsockname()[1]}',
                                  messages=messages, replies=replies, gate=gate)
        finally:
            gate.set()
            server.shutdown()
            thread.join(3)


def setup(source, server, **params):
    cfg = manifest(source)
    cfg['params'].update(service_url=server.url, **params)
    module = entry(source)
    ctx = initialize_policy(module.Policy(), cfg, source_id=source)
    connection, ping = server.messages.get(timeout=2)
    assert ping == {'type': 'ping'}
    return module, cfg, ctx, connection


def step(ctx, count, old, *, epoch=1, version=1):
    return step_actions(ctx, {'qpos': list(range(count + 1, count + 15))}, old, frames(),
                        SimpleNamespace(control_epoch=epoch, consumed_actions=count, config_version=version))
