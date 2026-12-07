from functools import partial
from rc_policy_sdk.testing import FixedActionBackend, expect_joints
from unittest.mock import patch
import json
from pathlib import Path

from rc_policy_sdk.testing import PolicyContractCase, example_config, load_entry

ROOT = Path(__file__).resolve().parents[1]


def build_case(tmp_path):
    entry = load_entry(ROOT, sources=('src',))
    config = example_config(ROOT)
    weights = tmp_path / 'weights'
    weights.mkdir()
    stats = {key: [n] * 14 for key, n in [('min', -1), ('max', 1), ('mean', 0), ('std', 1)]}
    (weights / 'config.json').write_text(json.dumps({'type': 'qwen3_5vla_ki_wan', 'chunk_size': 50}))
    (weights / 'stats.json').write_text(json.dumps({'arx_acone': {'observation.state': stats, 'action': stats}}))
    (weights / 'model.safetensors').write_bytes(b'fixture')
    profile = tmp_path / 'model.json'
    profile.write_text(json.dumps({'model': {'checkpoint': 'weights', 'workflow': 'two_stage'},
                                   'runtime': {'instruction': 'contract'}}))
    config['params']['model_config_path'] = str(profile)
    backend = FixedActionBackend(50)
    adapter = patch.object(entry, 'AsyncQwenPolicy', partial(entry.AsyncQwenPolicy, backend=backend))
    return PolicyContractCase(entry, config, expect_joints(backend.chunk_size, grippers=(6.15, 13.15)), backend=adapter,
                              after_release=backend.verify_closed,
                              inject_timeout=backend.inject_timeout)
