from rc_policy_sdk.testing import FixedActionBackend, expect_joints
from types import SimpleNamespace
import json
from pathlib import Path

from rc_policy_sdk.testing import PolicyContractCase, example_config, load_entry

ROOT = Path(__file__).resolve().parents[1]


class Gateway(FixedActionBackend):
    service = {"model": "fixture"}
    revision = "fixture"

    def monitor(self):
        return {}

    contract = SimpleNamespace(horizon=50, history=None)

    def check_health(self):
        pass

    def reset_episode(self):
        self.reset_context()

    def infer(self, qpos, images, task, timeout):
        return self.predict(qpos, images, task)


def build_case(tmp_path):
    entry = load_entry(ROOT, sources=('src',))
    config = example_config(ROOT)
    profile = json.loads((ROOT / 'model.json.example').read_text())
    profile.update(gateway='http://localhost:1', robot_id='fixture', model='fixture', api_key='fixture')
    path = tmp_path / 'model.json'
    path.write_text(json.dumps(profile))
    config['params']['model_config_path'] = str(path)
    backend = Gateway(50)
    factory = lambda: entry(backend_factory=lambda settings: backend)
    return PolicyContractCase(factory, config, expect_joints(50), after_release=backend.verify_closed,
                              inject_timeout=backend.inject_timeout)
