"""Native chain controller fixture and lifecycle receipts."""
import json
import sys
from pathlib import Path

import pytest
from chain_helpers import add_chain, add_policy
from config_helpers import read_config
from connector_helpers import MockRobot
from controller_helpers import until
from host_helpers import LocalPolicyProcess as PolicyProcess
from project_templates import template_path
from robot_control.controller import RobotController

SOURCE = '''
import json, time
from pathlib import Path
from rc_policy_sdk import BasePolicy, PolicyCapabilities
class Policy(BasePolicy):
    capabilities = PolicyCapabilities(configure=True, monitor=True)
    def configure(self, candidate, key, value, callback):
        if key != 'params.value': raise ValueError('unsupported configuration key')
        candidate['params']['value'] = json.loads(value)
        self.validate_config(candidate, policy_root=self.services.policy_root)
        callback('reinitialize')
    def validate_config(self, config, *, policy_root):
        if config['params']['value'] < 0: raise ValueError('invalid candidate value')
    def initialize(self, config, *, services):
        super().initialize(config, services=services)
        self.calls = 0
        if config['params']['value'] == 77 and not Path(config['params']['allow_77']).exists():
            raise ValueError('candidate unavailable')
    def step(self, state, action_chunk, images, *, call):
        time.sleep(self.policy_config['params'].get('delay', 0))
        self.calls += 1
        return self.make_result([state['qpos']] * 10)
    def reset(self): self.calls = 0
    def close(self):
        if hasattr(self, 'policy_config') and self.policy_config['id'] == 'a-1':
            marker = Path(self.policy_config['params']['allow_77']).with_name('fail_release')
            if marker.is_file():
                with marker.open('a') as stream: stream.write('release failed\\n')
                raise RuntimeError('injected release failure')
    def test(self): return self.policy_config['id']
    def change(self, value): return {'params.value': value}
    def monitor(self): return {'id': self.policy_config['id'], 'value': self.policy_config['params']['value']}
'''


def operation(controller, identity, expected='succeeded'):
    until(lambda: controller.get_operation(identity)['status'] in ('succeeded','failed','cancelled'), 8)
    value = controller.get_operation(identity)
    assert value['status'] == expected, json.dumps(value, ensure_ascii=False)
    return value


@pytest.fixture
def native_controller(tmp_path, request):
    root = tmp_path / 'policy'
    root.mkdir()
    for identity in ('a','b'):
        config = add_policy(root, identity, commands={
            'test': {'handler':'test', 'args':[]},
            'change': {'handler':'change', 'args':['int'], 'effect':'reload_policy'},
            'change-all': {'handler':'change', 'args':['int'], 'effect':'reload_all_policy'},
            'reinit': {'handler':'change', 'args':['int'], 'effect':'reinitialize_policy'},
        })
        config['hot_reloadable'] = []
        config['params']['allow_77'] = str(tmp_path / 'allow_77')
        (root / identity / 'policy.yaml').write_text(json.dumps(config))
        (root / identity / 'main.py').write_text(SOURCE)
        (root / identity / 'main.py').with_name("compose.yaml").write_text("services:\n  policy:\n    image: fixture:local\n")
    add_chain(root, ['a','b','a'])
    config = read_config(template_path(Path(__file__).resolve().parents[1] / 'rc.yaml'))
    config.update(policy_directory='policy', startup_policy='default_chain', outputs_directory='outputs', frequency_hz=100)
    if getattr(request, 'param', None) == 'external_a':
        external = tmp_path / 'external policies' / 'a'
        external.parent.mkdir()
        (root / 'a').rename(external)
        config['policy_sources'] = {'a': str(external)}
    config['timeouts'] = {'initialize_s':5, 'inference_s':3, 'release_s':.5}
    path = tmp_path / 'rc.yaml'
    path.write_text(json.dumps(config))
    children = []
    def factory(*args, **kwargs):
        child = PolicyProcess(*args, python_command=[sys.executable], **kwargs)
        children.append(child)
        return child
    controller = RobotController(path, robot=MockRobot(), process_factory=factory)
    controller.start()
    try:
        until(lambda: controller.status()['state'] in ('paused','fault'), 8)
        assert controller.status()['state'] == 'paused', list(controller.events.queue)
        yield controller, children, tmp_path
    finally:
        controller.submit('exit')
        assert controller.done.wait(10)
        assert not any(child.alive for child in children)
