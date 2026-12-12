"""The installed public class is directly usable with ordinary NumPy images."""
from pathlib import Path
import numpy as np
import pytest
from rc_example_policy import ExamplePolicy
from rc_policy_sdk import PolicyCall, PolicyImages, PolicyResult
from rc_policy_sdk.offline import LocalPolicyServices, OfflinePolicySession
from rc_policy_sdk.testing import example_config

ROOT = Path(__file__).resolve().parents[1]

def test_public_class_direct_call_and_close():
    config = example_config(ROOT)
    config['params']['chunk_size'] = 3
    services = LocalPolicyServices(source_id='example', instance_id=config['id'], policy_root=ROOT)
    policy = ExamplePolicy()
    images = PolicyImages.from_arrays({'head': np.zeros((3, 4, 3), dtype=np.uint8)}, timestamps={'head': 0.})
    try:
        policy.initialize(config, services=services)
        call = PolicyCall('direct', 0, 1, 1, services.identity.context_id)
        result = policy.step({'qpos': np.arange(14)}, [], images, call=call)
        assert isinstance(result, PolicyResult) and result.control is None
        assert np.array_equal(result.chunk.actions, np.tile(np.arange(14), (3, 1)))
        assert policy.policy_config is config and not images['head'].flags.writeable
        policy.reset()
    finally:
        policy.close()
        policy.close()
        services.close()


@pytest.mark.parametrize('reject', [False, True])
def test_only_managed_startup_shares_preflight_data(reject):
    caches = []

    class PreparedExample(ExamplePolicy):
        def validate_config(self, candidate, *, policy_root):
            super().validate_config(candidate, policy_root=policy_root)
            cache = self.get_initialization_cache()
            if cache is not None:
                if not caches:
                    caches.append(cache)
                    cache['message'] = candidate['params']['message']
                else:
                    assert cache is caches[0]
                if reject:
                    raise ValueError('invalid startup configuration')

        def initialize(self, config, *, services):
            assert self.get_initialization_cache() is caches[0]
            assert caches[0]['message'] == config['params']['message']
            super().initialize(config, services=services)

        def close(self):
            assert self.get_initialization_cache() is None
            assert caches == [{}]
            super().close()

    config = example_config(ROOT)
    policy = PreparedExample()
    policy.validate_config(config, policy_root=ROOT)
    assert caches == []
    if reject:
        with pytest.raises(ValueError, match='invalid startup configuration'):
            OfflinePolicySession(lambda: policy, config=config, source_id='example', policy_root=ROOT)
    else:
        with OfflinePolicySession(lambda: policy, config=config, source_id='example', policy_root=ROOT):
            assert policy.get_initialization_cache() is None
    assert caches == [{}]
