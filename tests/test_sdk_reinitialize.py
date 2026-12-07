"""Class-v2 handoffs keep the process/module and retire the entire old object."""
from contextlib import contextmanager
import socket
import threading
import time
from types import SimpleNamespace

import pytest

from rc_policy_sdk.worker import run_session
from rc_policy_sdk.wire import send_message, receive_message


SOURCE = '''
from pathlib import Path
from rc_policy_sdk import BasePolicy, PolicyCapabilities
class Policy(BasePolicy):
    capabilities = PolicyCapabilities(monitor=True)
    def initialize(self, config, *, services):
        super().initialize(config, services=services)
        self.root = Path(config['path'])
        with (self.root / 'log').open('a') as stream:
            stream.write('init:' + services.identity.context_id + '\\n')
        if config.get('fail'): raise ValueError('initialize failed')
    def validate_config(self, candidate, *, policy_root):
        if candidate.get('invalid'): raise ValueError('invalid candidate')
    def step(self, state, action_chunk, images, *, call):
        return self.make_result([[0] * 14])
    def monitor(self): return {'ok': 1}
    def noop(self): return None
    def close(self):
        with (self.root / 'log').open('a') as stream:
            stream.write('close:' + self.services.identity.context_id + '\\n')
        if self.policy_config.get('close_fail'): raise ValueError('close failed')
'''


@contextmanager
def worker(tmp_path, source=SOURCE, *, connector_switch=True, config=None):
    (tmp_path / 'main.py').write_text(source)
    left, right = socket.socketpair()
    left.settimeout(3)
    thread = threading.Thread(target=run_session, args=(right, tmp_path, 'class_reinitialize'))
    thread.start()
    cfg = {'path': str(tmp_path), 'params': {}, 'execution': {'control_mode': 'qpos'}, **(config or {})}
    def send(kind, **fields):
        send_message(left, {'type': kind, **fields})
    try:
        send('initialize', config=cfg, config_version=1, context_id='old',
             connector_switch_v1=connector_switch, tui_command_effects_v2=['reinitialize_policy'])
        yield send, lambda: receive_message(left), cfg
    finally:
        try: send('shutdown')
        except OSError: pass
        thread.join(3)
        left.close()
        assert not thread.is_alive()


def ready(recv):
    message = recv()
    assert message['type'] == 'ready', message
    assert message['policy_api_version'] == 2
    assert recv()['type'] == 'capabilities'
    return message


def release(send, recv):
    send('reinit_release', operation_id='r', config_version=1, context_id='old')
    response = recv()
    assert response['type'] == 'ack', response


def initialize(send, recv, cfg):
    send('reinit_initialize', operation_id='i', config_version=2, context_id='new', config=cfg)
    return recv()


def test_reinitialize_same_session_and_close_once(tmp_path):
    with worker(tmp_path) as (send, recv, cfg):
        ready(recv)
        send('reinit_validate', operation_id='v', config_version=1, context_id='old',
             new_config_version=2, config={**cfg, 'invalid': True})
        rejected = recv()
        assert rejected['type'] == 'error' and rejected['error_type'] == 'candidate_rejected'
        send('reinit_validate', operation_id='v2', config_version=1, context_id='old',
             new_config_version=2, config=cfg)
        assert recv()['type'] == 'ack'
        release(send, recv)
        result = initialize(send, recv, cfg)
        assert result['type'] == 'ack' and result['context_id'] == 'new'
        assert result['observe'] is False and result['monitor'] is True
    assert (tmp_path / 'log').read_text().splitlines() == ['init:old', 'close:old', 'init:new', 'close:new']


def test_connector_switch_can_reinitialize_without_declared_commands(tmp_path):
    with worker(tmp_path) as (send, recv, cfg):
        assert ready(recv)['connector_switch_v1'] is True
        release(send, recv)
        assert initialize(send, recv, cfg)['type'] == 'ack'


def test_old_services_cannot_access_new_resources(tmp_path):
    from rc_policy_sdk.host_services import HostPolicyServices
    channel = SimpleNamespace(context_id='old', config_version=1, global_proxy=object(),
                              rpc=lambda method, **payload: payload)
    old = HostPolicyServices(channel, source_id='a', instance_id='a-0', policy_root=tmp_path)
    assert old.image_leases.release_images('remote', 'request')['context_id'] == 'old'
    channel.context_id = 'new'
    with pytest.raises(RuntimeError, match='context'):
        old.image_leases.release_images('remote', 'request')
    with pytest.raises(RuntimeError, match='context'):
        old.globals


def test_host_advertises_reinitialize_and_sets_deadline(tmp_path):
    from rc_policy_sdk.host import PolicyHost
    class Peer: owner = None
    host = PolicyHost(tmp_path, 'a')
    peer = Peer()
    try:
        hello = host.dispatch(peer, dict(type='hello', owner_id='owner', protocol_version=1, image_protocol_version=1))
        assert hello['reinitialize_policy'] is True and hello['policy_api_version'] == 2
        host.owner = 'owner'
        host.runtime_id = 'runtime'
        host.sessions['session'] = dict(closed=False, timeouts={'inference': 10}, deadlines={}, commands={})
        host._send_runtime = lambda event: None
        before = time.monotonic()
        host.dispatch(peer, dict(type='dispatch', runtime_id='runtime', session_id='session', operation_timeout_s=.5,
                                 event=dict(type='reinit_release', operation_id='op')))
        assert before + .5 <= host.sessions['session']['deadlines']['operation'] <= time.monotonic() + .5
    finally:
        host.shutting_down = True


def test_failed_reinitialization_closes_partial_object_once_and_requires_cold_retry(tmp_path):
    with worker(tmp_path) as (send, recv, cfg):
        ready(recv)
        release(send, recv)
        assert initialize(send, recv, {**cfg, 'fail': True})['type'] == 'error'
        assert 'cold retry' in initialize(send, recv, cfg)['error']
    assert (tmp_path / 'log').read_text().splitlines() == ['init:old', 'close:old', 'init:new', 'close:new']


def test_close_waits_for_active_monitor(tmp_path):
    source = SOURCE.replace("def monitor(self): return {'ok': 1}", '''def monitor(self):
        import time
        (self.root / 'started').touch()
        while not (self.root / 'go').exists(): time.sleep(.005)
        return {'ok': 1}''')
    with worker(tmp_path, source) as (send, recv, cfg):
        ready(recv)
        send('monitor', monitor_id=1, monitor_epoch=1, config_version=1)
        deadline = time.monotonic() + 2
        while not (tmp_path / 'started').exists() and time.monotonic() < deadline: time.sleep(.005)
        assert (tmp_path / 'started').exists()
        try:
            send('reinit_release', operation_id='r', config_version=1, context_id='old')
            time.sleep(.05)
            assert 'close:' not in (tmp_path / 'log').read_text()
        finally:
            (tmp_path / 'go').touch()
        assert {recv()['type'], recv()['type']} == {'monitor_result', 'ack'}


def test_old_global_proxy_does_not_rebind(monkeypatch):
    from rc_policy_sdk import global_state
    from rc_policy_sdk.runtime import WorkerChannel
    class Memory:
        closed = False
        def snapshot(self): return 1, {'value': 1}
        def close(self): self.closed = True
    monkeypatch.setattr(global_state.SharedState, 'attach', lambda descriptor: Memory())
    left, right = socket.socketpair()
    channel = WorkerChannel(right)
    try:
        channel.attach_globals({'binding': {'context_id': 'old'}})
        old = channel.global_proxy
        assert old['value'] == 1
        channel.detach_globals()
        channel.attach_globals({'binding': {'context_id': 'new'}})
        with pytest.raises(RuntimeError, match='context'): old['value']
        with pytest.raises(RuntimeError, match='context'): old['value'] = 2
    finally:
        channel.detach_globals()
        left.close()
        right.close()
        channel.sender.close()


def test_close_exception_does_not_close_twice_or_allow_reinitialize(tmp_path):
    with worker(tmp_path, config={'close_fail': True}) as (send, recv, cfg):
        ready(recv)
        send('reinit_release', operation_id='r', config_version=1, context_id='old')
        response = recv()
        assert response['type'] == 'error' and 'close failed' in response['error']
        assert 'cold retry' in initialize(send, recv, cfg)['error']
    assert (tmp_path / 'log').read_text().splitlines() == ['init:old', 'close:old']


def test_non_opted_session_cannot_reinitialize(tmp_path):
    with worker(tmp_path, connector_switch=False) as (send, recv, cfg):
        ready(recv)
        assert 'opt in' in initialize(send, recv, cfg)['error']


def test_class_api_requires_initial_context_id(tmp_path):
    (tmp_path / 'main.py').write_text(SOURCE)
    left, right = socket.socketpair()
    left.settimeout(2)
    thread = threading.Thread(target=run_session, args=(right, tmp_path, 'missing_context'))
    thread.start()
    try:
        send_message(left, dict(type='initialize', config={}, config_version=1, connector_switch_v1=True))
        assert receive_message(left)['type'] == 'error'
    finally:
        left.close()
        thread.join(2)


def test_old_instance_and_bound_methods_collected_before_new_initialize(tmp_path):
    source = SOURCE.replace('from pathlib import Path', 'from pathlib import Path\nimport gc, weakref\nold = None')
    source = source.replace('        super().initialize(config, services=services)', '''        global old
        gc.collect()
        if old is not None and old() is not None: raise RuntimeError('old policy retained')
        old = weakref.ref(self)
        super().initialize(config, services=services)''')
    config = {'tui_commands': {'noop': {'handler': 'noop', 'args': [], 'effect': 'reinitialize_policy'}}}
    with worker(tmp_path, source, config=config) as (send, recv, cfg):
        ready(recv)
        release(send, recv)
        answer = initialize(send, recv, cfg)
        assert answer['type'] == 'ack', answer


def test_worker_rejects_legacy_entry_before_running_initialize(tmp_path):
    source = '''
from pathlib import Path
def initialize(config): Path(config['path'], 'legacy-started').touch()
def policy(context, state, action_chunk, images, config): return [[0] * 14]
def reset_context(context): pass
def release(context): pass
'''
    with worker(tmp_path, source) as (_, recv, _):
        response = recv()
        assert response['type'] == 'error' and 'legacy function' in response['error']
    assert not (tmp_path / 'legacy-started').exists()


def test_rc_rejects_host_without_class_api_v2(monkeypatch):
    import robot_control.host_client as module
    client = module.HostClient.__new__(module.HostClient)
    client.owner_id, client.host_id, client.expected = 'owner', 'a', {}
    monkeypatch.setattr(module, 'send_message', lambda *args: None)
    monkeypatch.setattr(module, 'receive_message', lambda *args: {'type': 'rpc_result', 'result': {
        'host_id': 'a', 'protocol_version': 1, 'image_protocol_version': 1, 'healthy': True}})
    with pytest.raises(RuntimeError, match='class API v2'):
        client._hello(object())
