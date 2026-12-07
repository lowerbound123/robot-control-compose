from direct_helpers import initialize_policy, step_actions
"""Contract tests: real geometry, callback and HTTP adapters; no paid requests."""
import copy
import json

import numpy as np
import pytest


from rc_llm_direction.actions import Decision, make_chunk, parse_decision
from rc_llm_direction.configuration import DEFAULT_PARAMS, validate_config
from rc_llm_direction.runtime import DirectionPolicy


def manifest(**params):
    return {'execution': {'mode': 'sync', 'call_every_actions': 1, 'control_mode': 'epos'},
            'hot_reloadable': [], 'params': {**copy.deepcopy(DEFAULT_PARAMS), 'task': 'put the block in the tray', **params}}


def with_test_provider(config, provider):
    return initialize_direction(config, {'type': 'deepseek', 'model': 'test'}, provider=provider)


def baseline():
    return np.array([.2, -.3, .4, .4, -.2, .7, -1., -.2, .3, .5, -.1, .4, -.3, -2.])


def test_parallel_grippers_and_noop_use_baseline():
    start = baseline()
    params = manifest(chunk_size=4)['params']
    chunk = make_chunk(start, Decision('open', 'close', False), params)
    np.testing.assert_allclose(chunk[:, 6], [-1.6, -2.2, -2.8, -3.4])
    np.testing.assert_allclose(chunk[:, 13], [-1.5, -1., -.5, 0.])
    np.testing.assert_array_equal(chunk[:, :6], np.tile(start[:6].astype(np.float32), (4, 1)))
    held = make_chunk(start, Decision('noop', 'noop', False), params)
    np.testing.assert_array_equal(held, np.tile(start.astype(np.float32), (4, 1)))


@pytest.mark.parametrize('raw', [
    {'left': 'home', 'right': 'noop', 'done': False},
    {'left': 'up', 'right': 'noop', 'done': 'false'},
    {'left': 'up', 'right': 'noop', 'done': 0},
    {'left': 'up', 'done': False},
    {'left': 'up', 'right': 'noop', 'done': False, 'distance': 5},
])
def test_decision_rejects_extra_fields_and_non_categories(raw):
    with pytest.raises(ValueError):
        parse_decision(raw)


@pytest.mark.parametrize('patch', [
    {'task': ''}, {'request_when_remaining': -1}, {'request_when_remaining': 30},
    {'chunk_size': True}, {'translation_m': float('nan')}, {'rotation_rad': 0},
    {'jpeg_quality': 101}, {'image_max_side': 0}, {'unknown': 1},
])
def test_configuration_fails_before_opening_client(patch):
    with pytest.raises(ValueError):
        validate_config(manifest(**patch))


class Runtime:
    def __init__(self):
        self.pauses = []
    def pause(self, reason):
        self.pauses.append(reason)


class Provider:
    """Only the external model is replaced in these callback tests."""
    def __init__(self, response):
        self.response, self.calls, self.closed = response, [], False
    def decide(self, task, prompt, images):
        self.calls.append((task, prompt, images))
        if isinstance(self.response, Exception):
            raise self.response
        return self.response
    def close(self):
        self.closed = True


def images():
    return {name: np.full((8, 12, 3), value, np.uint8)
            for name, value in zip(('head', 'left_wrist', 'right_wrist'), (25, 75, 125))}


def test_threshold_preserves_prefix_and_uses_tail_for_new_targets():
    provider = Provider(Decision('up', 'close', False))
    instance = with_test_provider(manifest(request_when_remaining=2, chunk_size=4), provider)
    prefix = np.tile(baseline(), (3, 1)).astype(np.float32)
    runtime = Runtime()
    passed = direction_step(instance, {'eef': [0] * 14}, prefix, {}, runtime)
    np.testing.assert_array_equal(passed, prefix)
    assert provider.calls == []
    prefix = prefix[:2]
    prefix[-1, 2] = .9
    result = direction_step(instance, {'eef': [0] * 14}, prefix, images(), runtime)
    np.testing.assert_array_equal(result[:2], prefix)
    assert result.shape == (6, 14)
    assert result[-1, 2] == pytest.approx(.95)
    assert result[-1, 13] == 0
    assert len(provider.calls) == 1
    assert runtime.pauses == []


def test_empty_uses_feedback_and_aba_calls_model_once():
    provider = Provider(Decision('forward', 'noop', False))
    instance = with_test_provider(manifest(), provider)
    runtime = Runtime()
    chunk = direction_step(instance, {'eef': baseline()}, [], images(), runtime)
    assert chunk[-1, 0] == pytest.approx(.25)
    # Native-chain A -> pass-through B -> A, same instance and snapshot.
    output = direction_step(instance, {'eef': baseline()}, chunk, images(), runtime)
    np.testing.assert_array_equal(output, chunk)
    assert len(provider.calls) == 1
    instance.reset()
    instance.close()
    assert provider.closed


def test_completion_requests_pause_and_returns_valid_placeholder():
    provider = Provider(Decision('noop', 'noop', True))
    instance = with_test_provider(manifest(), provider)
    runtime = Runtime()
    result = direction_step(instance, {'eef': baseline()}, [], images(), runtime)
    assert len(runtime.pauses) == 1
    assert result.shape == (1, 14) and np.isfinite(result).all()


def test_incomplete_camera_input_pauses_without_sending_request():
    provider = Provider(Decision('up', 'noop', False))
    instance = with_test_provider(manifest(), provider)
    runtime = Runtime()
    result = direction_step(instance, {'eef': baseline()}, [], {'head': images()['head']}, runtime)
    assert runtime.pauses and not provider.calls
    assert result.shape == (1, 14)


def initialize_direction(config, settings, *, provider=None):
    factory = None if provider is None else lambda settings: provider
    return initialize_policy(DirectionPolicy(provider_factory=factory, provider_settings=settings), config,
                             source_id='llm_direction')


def direction_step(policy, state, action_chunk, images, runtime):
    return step_actions(policy, state, action_chunk, images, runtime)
