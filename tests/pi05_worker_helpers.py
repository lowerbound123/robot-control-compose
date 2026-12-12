"""Local Pi05 worker setups for each robot profile."""
import json
import os
from pathlib import Path

import pytest
from config_helpers import read_config
from connector_helpers import MockRobot
from controller_helpers import until
from host_helpers import LocalPolicyProcess
from pi05_lift2_helpers import checkpoint_fixture
from robot_control.controller import RobotController
from source_helpers import policy_case

ROOT = Path(__file__).resolve().parents[1]


MODEL_BOUNDARY = '''
import numpy as np
import json
from pathlib import Path
_ProductionPolicy = Policy
class FixtureBackend:
    def __init__(self, config, root):
        self.chunk_size = config['execution']['chunk_size']
        self.root = root
    def event(self, name):
        with (self.root/'events.jsonl').open('a') as stream:
            stream.write(json.dumps({'event': name})+'\\n')
    def load(self): self.event('load')
    def warmup(self): self.event('warmup')
    def reset_context(self): self.event('reset')
    def close(self): self.event('close')
    def predict(self, qpos, images, instruction):
        assert all(image.flags.owndata and image.flags.writeable for image in images.values())
        self.event('predict')
        actions = np.full((self.chunk_size, 14), .1, np.float32)
        actions[:, 0] = .2 if instruction == 'task B' else .1
        actions[:, 6], actions[:, 13] = 2.5, 2.
        return actions
class Policy(_ProductionPolicy):
    def __init__(self):
        super().__init__(backend_factory=lambda config: FixtureBackend(config, Path(config['model']['checkpoint']).parent))
'''


@pytest.fixture
def running(tmp_path, monkeypatch):
    yield from running_source(tmp_path, monkeypatch, 'pi05_lift2')


def running_source(tmp_path, monkeypatch, source):
    from pi05_helpers import checkpoint_fixture as native_fixture
    policy_source = ROOT/'policy'/source
    folder = tmp_path/'policy'/source
    folder.mkdir(parents=True)
    path, *_ = (native_fixture if source == 'pi05' else checkpoint_fixture)(folder)
    manifest = read_config(policy_source/'policy.yaml.example')
    manifest['params']['model_config_path'] = str(path)
    (folder/'policy.yaml').write_text(json.dumps(manifest))
    (folder/'compose.yaml').write_text('services:\n  policy:\n    image: fixture:local\n')
    (folder/'main.py').write_text((policy_source/'main.py').read_text()+MODEL_BOUNDARY)
    monkeypatch.setenv('PYTHONPATH', str(policy_source/'src')+os.pathsep+os.environ.get('PYTHONPATH',''))
    config = read_config(ROOT/'configs/rc.mock.yaml.example')
    config['safety']['enabled'] = False
    config.update(policy_directory=str(folder.parent), startup_policy=source,
                  outputs_directory=str(tmp_path/'outputs'), frequency_hz=30,
                  timeouts={'initialize_s':10,'inference_s':5,'release_s':3})
    rc_config = tmp_path/'rc.yaml'
    rc_config.write_text(json.dumps(config))
    rc = RobotController(rc_config, robot=MockRobot({'image_size':[4,5]}), process_factory=LocalPolicyProcess)
    rc.start()
    try:
        until(lambda:rc._worker is not None and rc.status()['state']=='paused',10)
        yield rc, folder
    finally:
        rc.submit('exit')
        assert rc.done.wait(15),rc.status()
        assert rc.exit_code==0 and rc._pool._bytes==0


def events(folder):
    return [json.loads(line)['event'] for line in (folder/'events.jsonl').read_text().splitlines()]


@pytest.fixture(params=[policy_case('pi05'), policy_case('pi05_lift2')])
def running_tasks(request,tmp_path,monkeypatch):
    for rc,folder in running_source(tmp_path,monkeypatch,request.param):
        yield request.param,rc,folder
