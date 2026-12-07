from functools import partial
from ruamel.yaml import YAML
from unittest.mock import patch
import numpy as np
from pathlib import Path

from rc_policy_sdk.testing import PolicyContractCase, example_config, load_entry

ROOT = Path(__file__).resolve().parents[1]


class Provider:
    closed = False

    def decide(self, snapshots):
        return False

    def close(self):
        self.closed = True

    def verify_closed(self):
        assert self.closed


def build_case(tmp_path):
    entry = load_entry(ROOT, sources=('src',))
    config = example_config(ROOT)
    yaml = YAML(typ='safe')
    profile = yaml.load((ROOT / 'provider.yaml.example').read_text())
    profile['api_key'] = 'fixture'
    profile['task'] = 'contract'
    profile_file = tmp_path / 'provider.yaml'
    with profile_file.open('w') as output:
        yaml.dump(profile, output)
    config['params']['provider_config_path'] = str(profile_file)
    provider = Provider()
    adapter = patch.object(entry, 'FailurePolicy', partial(entry.FailurePolicy, provider=provider))
    incoming = np.arange(28, dtype='float32').reshape(2, 14)
    return PolicyContractCase(entry, config, lambda result: np.testing.assert_array_equal(result, incoming),
                              action_chunk=incoming, backend=adapter, after_release=provider.verify_closed)
