"""NumPy trajectory alignment and blending for policy actions.

SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""

import numpy as np


def _closest_pair(old, new):
    """Return the earliest pair of samples minimizing Euclidean distance."""
    distances = np.linalg.norm(old[:, None, :] - new[None, :, :], axis=2)
    return np.unravel_index(distances.argmin(), distances.shape)


def _action_matrices(old, new, error, dtype=np.float32):
    chunks = tuple(np.asarray(chunk, dtype=dtype) for chunk in (old, new))
    if any(chunk.ndim != 2 or chunk.shape[1] != 14 for chunk in chunks):
        raise ValueError(error)
    return chunks


class TemporalTransition:
    """Crossfade from the remaining commands onto a time-aligned prediction."""

    _GRIPPER_INDICES = [6, 13]

    def __init__(self, mode: str, window_steps: int | None, exponential_factor: float,
                 exponential_smoothing: float = 0.25):
        if mode not in ('linear', 'exponential'):
            raise ValueError(f'unsupported temporal transition mode: {mode}')
        for name, value in (('exponential_factor', exponential_factor),
                            ('exponential_smoothing', exponential_smoothing)):
            if value <= 0:
                raise ValueError(f'transition.{name} must be positive')
        if window_steps is not None and window_steps <= 0:
            raise ValueError('transition.window_steps must be positive')
        self.mode = mode
        self.window_steps = int(window_steps) if window_steps is not None else None
        self.exponential_factor = float(exponential_factor)
        self.exponential_smoothing = float(exponential_smoothing)

    def _weights(self, length):
        if length == 1:
            return np.ones(1, dtype=np.float32)
        phase = np.linspace(0, 1, length, dtype=np.float32)
        if self.mode == 'linear':
            return phase
        rise = 1 - np.exp(-(self.exponential_factor * self.exponential_smoothing) * phase)
        return phase if rise[-1] == 0 else rise / rise[-1]

    def _crossfade(self, old, new):
        weight = self._weights(len(new))[:, None]
        return old + weight * (new - old)

    def apply(self, old_actions: np.ndarray, new_actions: np.ndarray):
        old = np.asarray(old_actions, dtype=np.float32)
        result = np.array(new_actions, dtype=np.float32, copy=True)
        overlap = min(len(old), len(result))
        window = overlap if self.window_steps is None else min(self.window_steps, overlap)
        if window:
            result[:window] = self._crossfade(old[:window], result[:window])
        if window and result.ndim == 2 and result.shape[1] == 14:
            result[:window, self._GRIPPER_INDICES] = old[:window, self._GRIPPER_INDICES]
        return result


class ClosestPointOverlapTransition(TemporalTransition):
    """Align nearest action samples in time, then crossfade the shared interval."""

    def __init__(self):
        super().__init__('exponential', None, 5.0)

    def apply(self, old_actions: np.ndarray, new_actions: np.ndarray):
        old, new = _action_matrices(old_actions, new_actions,
                                    'closest-point alignment requires two (steps, 14) arrays',
                                    dtype=np.float64)
        if not len(old) or not len(new):
            return new.astype(np.float32)
        anchor_old, anchor_new = _closest_pair(old, new)
        offset = anchor_old - anchor_new
        start = max(0, offset)
        prediction = new[max(0, -offset):].copy()
        count = min(len(old) - start, len(prediction))
        prediction[:count] = self._crossfade(old[start:start + count], prediction[:count])
        return np.concatenate((old[:start], prediction)).astype(np.float32)


class TrajectoryAddTransition(TemporalTransition):
    """Join a pending and a predicted chunk at a selected pair of action samples."""

    mode = 'async-add'
    _TRUNK_MODES = frozenset(('close', 'now', 'tail'))
    SETTINGS = ('trunk_mode', 'trunk_smoothing', 'max_smoothing_steps',
                'exponential_factor', 'exponential_smoothing')

    def __init__(self, exponential_factor: float, exponential_smoothing: float = 0.25,
                 trunk_mode: str = 'tail', trunk_smoothing: bool = True,
                 max_smoothing_steps: int = -1):
        super().__init__('exponential', None, exponential_factor, exponential_smoothing)
        self.mode = type(self).mode
        selection = str(trunk_mode).strip().lower()
        if selection not in self._TRUNK_MODES:
            raise ValueError(f'transition.trunk_mode must be tail, close, or now; got {trunk_mode!r}')
        if type(trunk_smoothing) is not bool:
            raise ValueError('transition.trunk_smoothing must be a boolean')
        if type(max_smoothing_steps) is not int or (max_smoothing_steps < 1 and max_smoothing_steps != -1):
            raise ValueError('transition.max_smoothing_steps must be -1 or a positive integer')
        self.trunk_mode = selection
        self.trunk_smoothing = trunk_smoothing
        self.max_smoothing_steps = max_smoothing_steps

    def settings(self):
        return {name: getattr(self, name) for name in self.SETTINGS}

    def apply(self, old_actions: np.ndarray, new_actions: np.ndarray, *, preserve_first=False):
        old, new = _action_matrices(old_actions, new_actions,
                                    'async-add trajectories must be aligned 2D action arrays of width 14')
        if not len(old) or not len(new):
            return new.copy()

        if self.trunk_mode == 'close':
            i, j = _closest_pair(old, new)
        else:
            i = min(2, len(old) - 1) if self.trunk_mode == 'now' else len(old) - 1
            j = np.linalg.norm(new - old[i], axis=1).argmin()

        if self.trunk_mode == 'now' or not self.trunk_smoothing:
            return np.concatenate((old[:i], new[j:]))

        # A one-sample fade at the first pending target would drop that target.
        if preserve_first and i == 0 and not np.array_equal(old[0], new[j]):
            return np.concatenate((old[:1], new[j:]))

        width = min(i, j) + 1
        if self.max_smoothing_steps > 0:
            width = min(width, self.max_smoothing_steps)
        start = i + 1 - width
        blended = self._crossfade(old[start:i + 1], new[j + 1 - width:j + 1])
        return np.concatenate((old[:start], blended, new[j + 1:]))
