"""The installed public class is directly usable with ordinary NumPy images."""
from pathlib import Path
import numpy as np
from rc_example_policy import ExamplePolicy
from rc_policy_sdk import PolicyCall, PolicyImages, PolicyResult
from rc_policy_sdk.offline import LocalPolicyServices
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
