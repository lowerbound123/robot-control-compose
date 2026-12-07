"""Actual RC/UDS worker/shared-image lifecycle with the production policy entry."""
import json
import os
import shutil
import time

import numpy as np
import pytest

from config_helpers import read_config
from history_helpers import ROOT, model_file
from qwen_helpers import wait


def completed(controller, command):
    identity = controller.submit(command)
    def done():
        result = controller.get_operation(identity)
        return result if result and result['status'] in ('succeeded','failed','cancelled') else None
    return wait(done)


def events(directory, phase):
    path = directory / 'events.jsonl'
    if not path.exists(): return []
    return [row for line in path.read_text().splitlines(keepends=True) if line.endswith('\n')
            for row in [json.loads(line)] if row['phase'] == phase]


@pytest.fixture(params=[False, True])
def running(tmp_path, monkeypatch, request):
    from robot_control.controller import RobotController
    from connector_helpers import MockRobot
    from host_helpers import LocalPolicyProcess
    source = ROOT / 'policy/qwen35_history/main.py'
    assert source.exists(), 'production entry missing'
    root = tmp_path / 'policy/qwen35_history'
    root.mkdir(parents=True)
    manifest = read_config(ROOT / 'policy/qwen35_history/policy.yaml.example')
    manifest['params']['model_config_path'] = str(model_file(root, x=5, pipelined=request.param))
    (root / 'policy.yaml').write_text(json.dumps(manifest))
    (root / 'compose.yaml').write_text('services:\n  policy:\n    image: fixture:local\n')
    (root / 'main.py').write_text(source.read_text()+'''\nfrom pathlib import Path
from .test_backend import Model
_ProductionPolicy = Policy
class Policy(_ProductionPolicy):
    def __init__(self):
        super().__init__(backend_factory=lambda model: Model(Path(model['model']['checkpoint']).parent))
    def step(self, state, action_chunk, images, *, call):
        assert all(not image.flags.writeable for image in images.values())
        return super().step(state, action_chunk, images, call=call)
''')
    shutil.copyfile(ROOT / 'tests/fixtures/history_test_backend.py', root / 'test_backend.py')
    (root / 'controls.json').write_text(json.dumps({'value': .1}))
    package = str(ROOT / 'policy/qwen35_history/src')
    monkeypatch.setenv('PYTHONPATH', package+os.pathsep+os.environ.get('PYTHONPATH',''))
    class CameraRobot(MockRobot):
        def read_images(self):
            return {name: (np.full((4,5,3),value,np.uint8),time.monotonic())
                    for name,value in [('head',11),('left_wrist',22),('right_wrist',33)]}
    rc = read_config(ROOT / 'configs/rc.mock.yaml.example')
    rc['safety']['enabled'] = False
    rc.update(policy_directory=str(root.parent), startup_policy='qwen35_history',
              outputs_directory=str(tmp_path / 'outputs'), frequency_hz=30,
              timeouts={'initialize_s': 5,'inference_s': 4,'release_s': 2})
    path = tmp_path / 'rc.yaml'
    path.write_text(json.dumps(rc))
    controller = RobotController(path, robot=CameraRobot(), process_factory=LocalPolicyProcess)
    controller.start()
    try:
        wait(lambda: controller.status()['state'] == 'paused' and controller._worker is not None)
        yield controller, root
    finally:
        controller.submit('exit')
        assert controller.done.wait(15), controller.read_events()


def test_consumption_history_survives_shared_image_release_and_pause(running):
    controller, root = running
    assert completed(controller,'resume')['status'] == 'succeeded'
    wait(lambda: controller.status()['consumed'] >= 32
         and any(row['indices'] for row in events(root, 'predict_end')), timeout=10)
    assert completed(controller,'pause')['status'] == 'succeeded'
    with_history = [row for row in events(root,'predict_end') if row['indices']]
    assert with_history and all(value==11 for row in with_history for value in row['head'])
    old = len(events(root,'predict_end'))
    assert completed(controller,'resume')['status'] == 'succeeded'
    wait(lambda: len(events(root,'predict_end'))>old)
    assert events(root,'predict_end')[old]['indices']
    assert controller._worker.runnable


def test_hot_task_discards_inflight_work_and_cold_reload_releases_instance(running):
    controller, root = running
    worker = controller._worker
    assert completed(controller,'resume')['status'] == 'succeeded'
    wait(lambda: controller.status()['consumed'] >= 20)
    assert completed(controller,'policy qwen35_history switch-task "new task"')['status'] == 'succeeded'
    fresh = wait(lambda: next((r for r in events(root,'predict_end') if r['task']=='new task'), None))
    assert fresh['indices'] == [] and controller._worker is worker
    assert len(events(root,'load')) == 1
    assert completed(controller,'pause')['status'] == 'succeeded'
    assert completed(controller,f'policy qwen35_history switch-model "{root / "model.json"}"')['status'] == 'succeeded'
    assert controller.status()['state'] == 'paused'
    assert worker.cleanup_confirmed and not worker.has_readers
    assert len(events(root,'close')) == 1 and len(events(root,'load')) == 2


def test_hot_gripper_rules_update_and_save_without_reset(running):
    controller, root = running
    assert completed(controller, 'resume')['status'] == 'succeeded'
    wait(lambda: controller.status()['consumed'] >= 3)
    worker = controller._worker
    resets = len(events(root, 'reset'))
    for field, value, expected in [
        ('gripper_upper_threshold', -1.2, .04),
        ('gripper_upper_value', .125, .125),
        ('gripper_upper_threshold', 2.5, -1.),
        ('gripper_lower_value', -2., -1.),
        ('gripper_lower_threshold', -.5, -2.),
    ]:
        index = len(controller.robot.commands)
        assert completed(controller, f'policy qwen35_history config set params.{field} {value}')['status'] == 'succeeded'
        wait(lambda: any(np.allclose(row[[6, 13]], expected) for row in controller.robot.commands[index:]))
    assert completed(controller, 'policy qwen35_history config save')['status'] == 'succeeded'
    saved = read_config(root/'policy.yaml')['params']
    assert [saved[name] for name in ('gripper_upper_threshold','gripper_upper_value','gripper_lower_threshold','gripper_lower_value')] == [2.5,.125,-.5,-2.]
    assert controller._worker is worker and controller.status()['state'] == 'running'
    assert len(events(root, 'reset')) == resets and len(events(root, 'load')) == 1


def test_model_settings_save_original_json_and_keep_loaded_model(running):
    controller, root = running
    path = root / 'model.json'
    source = json.loads(path.read_text())
    source['execution']['replan_every_actions'] = 49
    path.write_text(json.dumps(source))
    # The instance retains its initialization snapshot despite external edits.
    shown = controller.query('policy qwen35_history config show')
    assert shown['model_config']['execution']['replan_every_actions'] == 5
    worker = controller._worker
    reply = completed(controller, 'policy qwen35_history config set model_config.execution.replan_every_actions 7')
    assert reply['status'] == 'succeeded'
    assert reply['result']['configuration_effect'] == 'reset'
    assert len(events(root, 'load')) == 1
    assert controller.query('policy qwen35_history config show')['model_config']['execution']['replan_every_actions'] == 7
    public = controller.show_active_policy_config()
    assert public['model_config']['execution']['replan_every_actions'] == 7
    assert '_model_config_snapshot' not in public['params']
    assert completed(controller, 'policy qwen35_history config save')['status'] == 'succeeded'
    assert json.loads(path.read_text())['execution']['replan_every_actions'] == 7
    assert '_model_config_snapshot' not in read_config(root / 'policy.yaml')['params']
    assert controller._worker is worker
    saved = path.read_bytes()
    path.write_text('external edit must not be read during candidate reinitialization')
    reply = completed(controller, 'policy qwen35_history config set model_config.inference.num_inference_steps 5')
    assert reply['status'] == 'succeeded', reply
    assert reply['result']['configuration_effect'] == 'reinitialize'
    assert len(events(root, 'load')) == 2
    assert controller.query('policy qwen35_history config show')['model_config']['execution']['replan_every_actions'] == 7
    assert controller.status()['state'] == 'paused'
    # Explicit switch reloads from disk, instead of retaining the live candidate.
    path.write_bytes(saved)
    reply = completed(controller, f'policy qwen35_history switch-model "{path}"')
    assert reply['status'] == 'succeeded', reply
    assert controller.query('policy qwen35_history config show')['model_config']['inference']['num_inference_steps'] is None


def test_external_async_consumes_while_policy_waits_and_rc_trims_response(running, monkeypatch):
    controller, root = running
    accepted = []
    original = controller.buffer.accept
    def capture(token, actions):
        result = original(token, actions)
        accepted.append((token.consumed, controller.buffer.last_trim))
        return result
    monkeypatch.setattr(controller.buffer, 'accept', capture)
    (root / 'controls.json').write_text(json.dumps({'value': .1, 'delay': .4}))
    assert completed(controller, 'policy qwen35_history config set execution.mode async')['status'] == 'succeeded'
    assert completed(controller, 'resume')['status'] == 'succeeded'
    wait(lambda: len(events(root, 'predict_start')) >= 2)
    count = controller.status()['consumed']
    wait(lambda: controller.status()['consumed'] >= count + 2)
    assert len(events(root, 'predict_end')) < len(events(root, 'predict_start'))
    wait(lambda: any(start > 0 and trim >= 2 for start, trim in accepted))
    assert controller.status()['state'] == 'running'
    assert controller._worker.runnable
