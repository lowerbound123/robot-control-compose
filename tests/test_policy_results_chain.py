"""End-to-end native chain result and image lease ordering with real workers."""
import json

import pytest
from chain_controller_helpers import native_controller as native_controller, operation
from controller_helpers import until


@pytest.mark.parametrize('waiting', [False, True])
@pytest.mark.parametrize('fail_later', [False, True])
def test_chain_report_waits_for_last_cell_and_real_release_proof(native_controller, waiting, fail_later):
    controller, children, root = native_controller
    events, gate = root / 'calls', root / 'allow-finish'
    source = fr"""
import json, time
from pathlib import Path
from rc_policy_sdk import BasePolicy, FinishRequest
class Policy(BasePolicy):
    def initialize(self, config, *, services):
        super().initialize(config, services=services)
        self.calls = 0
    def step(self, state, action_chunk, images, *, call):
        self.calls += 1
        config = self.policy_config
        with open({str(events)!r}, 'a') as stream:
            stream.write(json.dumps([config['id'], self.calls]) + '\n')
        control = FinishRequest('chain result', outcome='terminated') if config['id'] == 'a-0' else None
        if config['id'] == 'b':
            while not Path({str(gate)!r}).exists():
                assert not images['head'].flags.writeable
                time.sleep(.005)
            if {fail_later!r}: raise RuntimeError('later stage failed')
        return self.make_result([[.9] * 14], control=control)
    def reset(self): self.calls = 0
    def test(self): return self.calls
    def change(self, value): return {{'params.value': value}}
"""
    for identity in ('a', 'b'):
        (root / 'policy' / identity / 'main.py').write_text(source)
    token = operation(controller, controller.manage_policy('open'))['result']['token']
    operation(controller, controller.manage_policy('apply', ['a', 'b', 'a'], token=token))
    worker = controller._worker
    if waiting:
        operation(controller, controller.submit_control('take'))
        identity = controller.submit_policy_wait()
    else:
        operation(controller, controller.submit('resume'))
    try:
        until(lambda: events.exists() and '["b", 1]' in events.read_text())
        with controller._lock:
            lease = controller._inflight['lease']
            assert not lease._released
            assert controller.status()['control_owner'] == 'policy'
            if waiting:
                assert not controller.get_policy_result(identity)['finished']
        gate.touch()
        if fail_later:
            until(lambda: worker.cleanup_confirmed, 8)
            if waiting:
                assert controller.get_policy_result(identity)['status'] == 'failed'
                assert 'later stage failed' in controller.get_policy_result(identity)['reason']
        else:
            until(lambda: controller.status()['state'] == 'paused')
            assert [json.loads(line) for line in events.read_text().splitlines()] == [['a-0', 1], ['b', 1], ['a-1', 1]]
            assert len([child for child in children if child.alive]) == 3
            if waiting:
                result = controller.get_policy_result(identity)
                assert result['status'] == 'succeeded'
                assert result['result']['source'] == {'policy_id': 'a-0', 'cell': 1}
        until(lambda: lease._released)
        assert controller.status()['consumed'] == 0
        assert controller.status()['queue_remaining'] == 0
        assert controller.status()['control_owner'] == ('mcp' if waiting else 'policy')
    finally:
        gate.touch()
