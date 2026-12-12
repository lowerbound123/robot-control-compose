"""Direction policy, synthetic images and provider-independent calls."""
import copy

import numpy as np
from policy_v2_helpers import initialize_policy, step_actions


def manifest(**params):
    from rc_llm_direction.configuration import DEFAULT_PARAMS

    return {'execution': {'mode': 'sync', 'call_every_actions': 1, 'control_mode': 'epos'},
            'hot_reloadable': [], 'params': {**copy.deepcopy(DEFAULT_PARAMS), 'task': 'put the block in the tray', **params}}


def baseline():
    return np.array([.2, -.3, .4, .4, -.2, .7, -1., -.2, .3, .5, -.1, .4, -.3, -2.])


class Runtime:
    def __init__(self):
        self.pauses = []
    def pause(self, reason):
        self.pauses.append(reason)


def images():
    return {name: np.full((8, 12, 3), value, np.uint8)
            for name, value in zip(('head', 'left_wrist', 'right_wrist'), (25, 75, 125))}


def initialize_direction(config, settings, *, provider=None):
    from rc_llm_direction.runtime import DirectionPolicy

    factory = None if provider is None else lambda settings: provider
    return initialize_policy(DirectionPolicy(provider_factory=factory, provider_settings=settings), config,
                             source_id='llm_direction')


def direction_step(policy, state, action_chunk, images, runtime):
    return step_actions(policy, state, action_chunk, images, runtime)
