"""Bind SDK test helpers to this bundle, independent of the working directory."""
from functools import partial
from pathlib import Path

from rc_policy_sdk.testing_direct import initialize_policy, policy_call, policy_images, step_actions

__all__ = ['initialize_policy', 'policy_call', 'policy_images', 'step_actions']

initialize_policy = partial(initialize_policy, policy_root=Path(__file__).resolve().parents[1])
