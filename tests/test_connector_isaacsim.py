from types import SimpleNamespace

import numpy as np
import pytest

from simulation_helpers import module


def test_action_indices_and_no_duplicate_render_frames():
    adapter = module("isaacsim")
    engine = adapter.Engine.__new__(adapter.Engine)
    calls = []
    engine.action = SimpleNamespace
    engine.arm = SimpleNamespace(apply_action=calls.append)
    engine.indices = np.arange(16)[::-1]
    engine.apply({"right": np.arange(8.0)})
    assert len(calls) == 1
    assert calls[0].joint_indices.tolist() == list(range(8))[::-1]
    frame = {}
    engine.app = SimpleNamespace(is_running=lambda: True)
    engine.world = SimpleNamespace(step=lambda render: None, current_time=1.0)
    engine.cameras = {
        "head": SimpleNamespace(
            get_current_frame=lambda: frame, get_rgba=lambda: np.zeros((4, 5, 4), np.uint8)
        )
    }
    engine.last_frame = {}
    assert not engine.step(True)
    frame["rendering_frame"] = 1
    assert engine.step(True)["head"].shape == (4, 5, 3)
    assert not engine.step(True)
    engine.app.is_running = lambda: False
    with pytest.raises(RuntimeError, match="stopped"):
        engine.step(False)


def test_kit_not_imported_in_client():
    import sys

    before = {n for n in sys.modules if n.startswith(("omni.", "isaacsim."))}
    module("isaacsim")
    assert {n for n in sys.modules if n.startswith(("omni.", "isaacsim."))} == before
