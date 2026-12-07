"""The suffix has independent per-sample validity, time conditioning and attention boundaries."""
from types import SimpleNamespace

import pytest

torch = pytest.importorskip("torch")


def test_suffix_keeps_time_condition_and_validity_separate_from_action_tokens():
    from rc_pi05_lift2 import modeling as module
    expert = module.PI05Pytorch.__new__(module.PI05Pytorch)
    torch.nn.Module.__init__(expert)
    expert.config = SimpleNamespace(min_period=.1, max_period=10., chunk_size=3)
    expert.action_in_proj = torch.nn.Linear(2, 4)
    expert.time_mlp_in = torch.nn.Linear(4, 4)
    expert.time_mlp_out = torch.nn.Linear(4, 4)
    time = torch.tensor([.25, .75])
    actions = torch.arange(12, dtype=torch.float32).reshape(2, 3, 2)
    time_angles = time.double()[:, None] * (2 * torch.pi / torch.tensor([.1, 10.], dtype=torch.float64))
    position = torch.cat([time_angles.sin(), time_angles.cos()], dim=-1).float()
    expected_condition = torch.nn.functional.silu(expert.time_mlp_out(
        torch.nn.functional.silu(expert.time_mlp_in(position))))
    supplied = torch.tensor([[1., 0., -2.], [0., 1., 0.]])
    for mask in (None, supplied, supplied.bool()):
        tokens, valid, starts, condition = expert.embed_suffix(actions, time, mask)
        torch.testing.assert_close(tokens, expert.action_in_proj(actions))
        torch.testing.assert_close(condition, expected_condition)
        assert valid.dtype == starts.dtype == torch.bool
        torch.testing.assert_close(valid, torch.ones_like(supplied, dtype=torch.bool) if mask is None else mask.bool())
        torch.testing.assert_close(starts, torch.tensor([[True, False, False]]).expand(2, 3))
        if mask is not None:
            assert valid.data_ptr() != mask.data_ptr()
    for bad in (torch.ones(2, 1), torch.ones(3), torch.ones(2, 3, 1)):
        with pytest.raises(ValueError, match='mask'):
            expert.embed_suffix(actions, time, bad)
