"""Explicit class invocation helpers for algorithm tests using local services."""
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from rc_policy_sdk import PolicyCall, PolicyImages, PolicyResult, PauseRequest, FinishRequest
from rc_policy_sdk.actions import ActionChunk, normalize_actions
from rc_policy_sdk.offline import LocalPolicyServices

ROOT = Path(__file__).resolve().parents[1]


def initialize_policy(policy, config, *, source_id, policy_root=None):
    services = LocalPolicyServices(source_id=source_id, instance_id=config.get('id', source_id),
                                   policy_root=policy_root or ROOT / 'policy' / source_id)
    try:
        policy.initialize(config, services=services)
    except BaseException:
        try:
            policy.close()
        finally:
            services.close()
        raise
    return policy


def policy_call(policy, metadata=None):
    metadata = metadata or SimpleNamespace()
    return PolicyCall(observation_id=getattr(metadata, 'observation_id', 'test-observation'),
                      consumed_actions=getattr(metadata, 'consumed_actions', 0),
                      control_epoch=getattr(metadata, 'control_epoch', 1),
                      config_version=getattr(metadata, 'config_version', 1),
                      context_id=policy.services.identity.context_id,
                      action_stats=getattr(metadata, 'action_stats', {}),
                      defer_action_transition=getattr(metadata, 'defer_action_transition', False))


def policy_images(frames):
    if isinstance(frames, PolicyImages):
        return frames
    # Older low-level transport fixtures may attach explicit capture descriptors.
    # Default test frames have a fixed synthetic capture time, never wall time.
    descriptors = getattr(frames, 'descriptors', {})
    timestamps = {name: descriptors.get(name, {}).get('timestamp', 1.) for name in frames}
    return PolicyImages.from_arrays(frames, timestamps=timestamps)


def step_actions(policy, state, action_chunk, images, metadata=None):
    result = policy.step(state, action_chunk, policy_images(images), call=policy_call(policy, metadata))
    assert isinstance(result, PolicyResult)
    assert not result.chunk.actions.flags.writeable
    if isinstance(result.control, PauseRequest):
        metadata.pause(result.control.reason)
    elif isinstance(result.control, FinishRequest):
        metadata.finish(result.control.message, outcome=result.control.outcome)
    chunk = result.chunk
    if chunk.transition is not None or chunk.clipped is not None:
        return chunk
    mode = policy.policy_config['execution']['control_mode']
    return chunk.payload() if mode == 'mixed' else chunk.actions


def assert_action_equal(actual, expected):
    left, right = normalize_actions(actual), normalize_actions(expected)
    np.testing.assert_array_equal(left.actions, right.actions)
    assert left.modes == right.modes
    if right.clipped is not None:
        np.testing.assert_array_equal(left.clipped, right.clipped)
    assert left.transition == right.transition
