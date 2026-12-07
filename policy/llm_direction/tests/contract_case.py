from ruamel.yaml import YAML
import numpy as np
from pathlib import Path

from rc_policy_sdk.testing import PolicyContractCase, example_config, load_entry

ROOT = Path(__file__).resolve().parents[1]


class Provider:
    closed = False

    def decide(self, task, prompt, images):
        from rc_llm_direction.actions import Decision
        assert len(images) == 3
        return Decision('noop', 'noop', False)

    def close(self):
        self.closed = True

    def verify_closed(self):
        assert self.closed


def build_case(tmp_path):
    entry = load_entry(ROOT, sources=('src',))
    config = example_config(ROOT)
    config['params']['task'] = 'contract'
    yaml = YAML(typ='safe')
    profile = yaml.load((ROOT / 'provider.yaml.example').read_text())
    profile['api_key'] = 'fixture'
    profile_file = tmp_path / 'provider.yaml'
    with profile_file.open('w') as output:
        yaml.dump(profile, output)
    config['params']['provider_config_path'] = str(profile_file)
    provider = Provider()
    factory = lambda: entry(provider_factory=lambda settings, **kwargs: provider)
    expected = np.zeros((config['params']['chunk_size'], 14))
    return PolicyContractCase(factory, config, lambda result: np.testing.assert_allclose(result.chunk.actions, expected),
                              after_release=provider.verify_closed)
