"""Isolated configuration transactions over a socket pair."""
import socket
import threading
from contextlib import contextmanager

from rc_policy_sdk.wire import receive_message, send_message
from rc_policy_sdk.worker import run_session

POLICY = '''
import threading
from rc_policy_sdk import BasePolicy, PolicyCapabilities
class Policy(BasePolicy):
    capabilities = PolicyCapabilities(monitor=True, configure=True)
    def initialize(self, config, *, services):
        super().initialize(config, services=services)
        self.params = config['params']
        self.resets = 0
        self.saved = None
    def step(self, state, action_chunk, images, *, call):
        assert self.params is self.policy_config['params']
        return self.make_result([[self.params['amount']] * 14])
    def reset(self):
        self.resets += 1
        if self.params['amount'] == 99: raise ValueError('reset failed')
    def monitor(self):
        assert self.params is self.policy_config['params']
        return {'amount': self.params['amount'], 'resets': self.resets}
    def configure(self, config, key, value, callback):
        if key == 'expired':
            self.saved('reset')
        elif key == 'thread':
            errors = []
            def run():
                try: callback('reset')
                except RuntimeError: errors.append(1)
            thread = threading.Thread(target=run)
            thread.start(); thread.join()
            assert errors == [1]
        elif key == 'metadata':
            config['id'] = 'changed'
        elif key == 'mode':
            config["execution"]["control_mode"] = value
        else:
            config["params"]["amount"] = int(value)
            if key == 'reset': callback("reset"); callback("reset")
            if key == 'reinitialize': callback("reinitialize")
            if key == 'conflict': callback("reset"); callback("reinitialize")
            if key == 'reject': raise ValueError('bad value')
        self.saved = callback
'''


@contextmanager
def worker(tmp_path, source=POLICY, *, connector_switch=False, resume_context=False):
    (tmp_path / 'main.py').write_text(source)
    left, right = socket.socketpair()
    left.settimeout(3)
    thread = threading.Thread(target=run_session, args=(right, tmp_path, 'configure_test'))
    thread.start()
    config = {'id': 'example-0', 'params': {'amount': 1}, 'execution': {'control_mode': 'qpos'}, 'hot_reloadable': []}
    def send(kind, **extras):
        send_message(left, dict(type=kind, operation_id=kind, config_version=1, context_id='old', **extras))
    try:
        send('initialize', config=config, configure=True, connector_switch_v1=connector_switch,
             resume_context_v1=resume_context)
        ready = receive_message(left)
        assert ready['type'] == 'ready'
        receive_message(left)
        yield send, lambda: receive_message(left), ready, config
    finally:
        try: send('shutdown')
        except OSError: pass
        thread.join(3)
        left.close()
        assert not thread.is_alive()
