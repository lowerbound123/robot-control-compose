from rc_policy_sdk.testing import FixedActionBackend, expect_joints
import json
from pathlib import Path

from rc_policy_sdk.testing import PolicyContractCase, example_config, load_entry

ROOT = Path(__file__).resolve().parents[1]


class Gateway(FixedActionBackend):
    def monitor(self):
        return {}

    def check_health(self):
        pass

    def abort(self):
        pass


def build_case(tmp_path):
    entry = load_entry(ROOT, sources=('src',))
    config = example_config(ROOT)
    service = {'address': 'ws://localhost:1', 'model': 'internvla_a15', 'robot_id': 'fixture',
               'api_key': 'fixture', 'embodiment': 'dual-arm'}
    profile = tmp_path / 'model.json'
    profile.write_text(json.dumps({'service': service, 'runtime': {'instruction': 'contract'}}))
    config['params']['model_config_path'] = str(profile)
    backend = Gateway(50)
    factory = lambda: entry(backend_factory=lambda settings: backend)
    return PolicyContractCase(factory, config, expect_joints(backend.chunk_size, grippers=(6.15, 13.15)),                               after_release=backend.verify_closed,
                              inject_timeout=backend.inject_timeout)
