"""Real geometry and callback checks without paid requests."""
import json
import sys
from pathlib import Path

import numpy as np
import pytest
from llm_direction_helpers import baseline, initialize_direction, manifest
from scipy.spatial.transform import Rotation

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'policy/llm_direction/src'))
from rc_llm_direction.actions import Decision, make_chunk, parse_decision
from rc_llm_direction.configuration import validate_config


def with_test_provider(config, provider):
    return initialize_direction(config, {'type': 'deepseek', 'model': 'test'}, provider=provider)


@pytest.mark.parametrize('motion,axis,sign', [
    ('forward', 0, 1), ('backward', 0, -1), ('left', 1, 1), ('right', 1, -1),
    ('up', 2, 1), ('down', 2, -1), ('twist-clockwise', 3, 1),
    ('twist-counterclockwise', 3, -1), ('tilt-down-toward-table', 4, 1),
    ('tilt-up-away-from-table', 4, -1), ('turn-left-across-table', 5, 1),
    ('turn-right-across-table', 5, -1),
])
def test_directions_agree_with_mcp_at_rotated_pose(motion, axis, sign):
    from robot_control.direct import DirectMotion
    from robot_control.direct_commands import parse_commands
    start = baseline()
    params = manifest()['params']
    result = make_chunk(start, Decision(motion, 'noop', False), params)
    direct = DirectMotion({}, 30, None, None, None)
    _, expected, _ = direct._resolve(parse_commands('left:' + motion)[0], {'eef': start, 'qpos': start})
    np.testing.assert_allclose(result[-1, :7], expected['left']['values'], atol=1e-7)
    np.testing.assert_array_equal(result[:, 7:], np.tile(start[7:].astype(np.float32), (30, 1)))
    if axis < 3:
        assert result[-1, axis] == pytest.approx(start[axis] + sign * .05)
        assert result[0, axis] == pytest.approx(start[axis] + sign * .05 / 30)
    else:
        relative = Rotation.from_euler('xyz', start[3:6]).inv() * Rotation.from_euler('xyz', result[0, 3:6])
        expected_delta = np.zeros(3)
        expected_delta[axis - 3] = sign * .1 / 30
        np.testing.assert_allclose(relative.as_rotvec(), expected_delta, atol=1e-7)
    np.testing.assert_array_equal(start, baseline())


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
