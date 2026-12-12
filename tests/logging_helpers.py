"""Log delivery from a controller with a mock robot."""
import json
import time
from types import SimpleNamespace

import numpy as np
import pytest
from config_helpers import connector_config
from connector_helpers import MockRobot
from robot_control.controller import RobotController


@pytest.fixture
def rc(tmp_path):
    policy = tmp_path/'policy'/'hold'
    policy.mkdir(parents=True)
    (policy/'main.py').write_text('def policy(*args): pass\n')
    (policy/'compose.yaml').write_text('services:\n  policy:\n    image: fixture:local\n')
    (policy/'policy.yaml').write_text(json.dumps({'schema_version': 3, 'id': 'hold',
        'execution': {'mode': 'sync', 'call_every_actions': 1, 'control_mode': 'qpos'},
        'params': {}, 'hot_reloadable': []}))
    config = {
        'schema_version': 3, 'frequency_hz': 30,
        'policy_directory': 'policy',
        'startup_policy': 'hold', 'robot': {'connector': 'body'},
        'safety': {'enabled': False, 'reference_frequency_hz': 50, 'max_delta_per_step': [.1]*14},
        'reset_qpos': [0]*14, 'outputs_directory': 'outputs',
    }
    path = tmp_path / 'rc.yaml'
    path.write_text(json.dumps(connector_config(config)))
    controller = RobotController(path, robot=MockRobot(), process_factory=lambda *a, **k: None)
    yield controller
    if controller._recorder._manager is not None:
        assert not controller._recorder.shutdown(time.monotonic()+5)
    controller.close_unstarted()


def deliver_actions(rc, request_id, count, *, consumed=0):
    rc._identity = 'hold'
    record = rc.registry.get('hold')
    token = rc.buffer.begin_request()
    for _ in range(consumed):
        rc.buffer.consume()
    response = {'type': 'result', 'request_id': request_id, 'images_released': True,
                'generation': token.generation, 'config_version': record.version,
                'actions': np.zeros((count, 14)).tolist()}
    rc._worker = type('Reader', (), {'poll': lambda self: response, 'alive': True, 'runnable': True, 'config_version': 1})()
    rc._inflight = {'id': request_id, 'token': token, 'worker': rc._worker,
                    'lease': SimpleNamespace(release=lambda: None)}
    rc._collect_prediction()
