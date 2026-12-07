from functools import partial
from rc_policy_sdk.testing import FixedActionBackend, expect_joints
from unittest.mock import patch
import json
from pathlib import Path

from rc_policy_sdk.testing import PolicyContractCase, example_config, load_entry

ROOT = Path(__file__).resolve().parents[1]


class Gateway(FixedActionBackend):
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
    adapter = patch.object(entry, 'AsyncMaasPolicy', partial(entry.AsyncMaasPolicy, backend=backend))
    return PolicyContractCase(entry, config, expect_joints(backend.chunk_size, grippers=(6.15, 13.15)), backend=adapter,
                              after_release=backend.verify_closed,
                              inject_timeout=backend.inject_timeout)
