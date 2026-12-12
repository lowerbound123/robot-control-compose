"""Explicit action and control results from a successful step."""
from dataclasses import dataclass
from .actions import ActionChunk, normalize_actions, validate_action_modes


@dataclass(frozen=True)
class PauseRequest:
    reason: str = ""

    def __post_init__(self):
        if type(self.reason) is not str:
            raise ValueError('pause reason must be text')


@dataclass(frozen=True)
class FinishRequest:
    message: str = ""
    outcome: str = 'completed'

    def __post_init__(self):
        if type(self.message) is not str:
            raise ValueError('finish message must be text')
        if self.outcome not in ('completed', 'terminated'):
            raise ValueError('finish outcome must be completed or terminated')


@dataclass(frozen=True)
class PolicyResult:
    chunk: ActionChunk
    control: PauseRequest | FinishRequest | None = None

    def __post_init__(self):
        if not isinstance(self.chunk, ActionChunk):
            raise TypeError('PolicyResult requires an ActionChunk')
        if self.control is not None and not isinstance(self.control, (PauseRequest, FinishRequest)):
            raise TypeError('invalid policy control result')
        object.__setattr__(self, 'chunk', normalize_actions(self.chunk))


def validate_result(result, control_mode='qpos', *, defer_action_transition=False):
    if not isinstance(result, PolicyResult):
        raise TypeError('step must return PolicyResult (Policy API v2)')
    # Construction already validates and copies the chunk. Only the receiving
    # session's execution mode and transition permission remain to check.
    checked = PolicyResult(result.chunk, result.control)
    chunk = checked.chunk
    validate_action_modes(chunk.modes, control_mode)
    if chunk.transition is not None and not defer_action_transition:
        raise ValueError('action_transition was not enabled for this call')
    return checked


def merge_control(left, right):
    if isinstance(left, PauseRequest):
        return left
    if isinstance(right, PauseRequest):
        return right
    return left if left is not None else right
