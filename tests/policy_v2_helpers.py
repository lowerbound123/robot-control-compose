"""Root tests choose the bundle explicitly by source identity."""
from pathlib import Path

from rc_policy_sdk.testing_direct import (assert_action_equal, initialize_policy as initialize,
                                          policy_call, policy_images, step_actions)


__all__ = ['assert_action_equal', 'initialize_policy', 'policy_call', 'policy_images', 'step_actions']


def initialize_policy(policy, config, *, source_id, policy_root=None):
    root = policy_root or Path(__file__).resolve().parents[1] / 'policy' / source_id
    return initialize(policy, config, source_id=source_id, policy_root=root)
