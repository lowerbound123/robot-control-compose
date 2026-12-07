"""Track initial language generation and schedule periodic background refreshes."""
from collections import deque
from contextlib import contextmanager
import logging

from rc_policy_sdk.actions import ActionChunk
from rc_a2_optimized_lift2.runtime import HistoryPolicy

REFRESH_CHUNKS = 4
ACTION_TIMINGS = {
    'action_ms': 'predict_ms',
    'action_processor_ms': 'processor_ms',
    'action_prefix_ms': 'prefix_ms',
    'action_camera_ms': 'action_camera_ms',
    'action_history_video_ms': 'action_history_video_ms',
    'action_lm_prefill_ms': 'action_lm_prefill_ms',
    'action_denoise_ms': 'denoise_ms',
    'action_post_ms': 'post_ms',
}


class OptimizedPolicy(HistoryPolicy):
    def __init__(self, config, *, backend=None, **kwargs):
        if backend is None:
            from .backend import OptimizedBackend
            backend = OptimizedBackend(config, robot_type=self.robot_type, initial_language_scope=self._initial_language)
        self._chunks = 0
        self._refreshes = deque()
        super().__init__(config, backend=backend, **kwargs)
        self._record(language_refresh_chunks=REFRESH_CHUNKS, language_refresh_completed=0,
                     language_refresh_pending=0, language_refresh_error='')

    @contextmanager
    def _initial_language(self):
        self._record(language_refresh_pending=1)
        try:
            yield
        except Exception as exc:
            self._record(language_refresh_pending=0, language_refresh_error=f'{type(exc).__name__}: {exc}'[:512])
            raise
        else:
            self._record(language_refresh_pending=0, language_refresh_completed=1, language_refresh_error='')

    def monitor(self):
        snapshot = super().monitor()
        return {
            'subtask': snapshot['subtask'],
            'memory': snapshot.get('memory', ''),
            'scene': snapshot.get('scene', ''),
            **{label: snapshot.get(source, 0.) for label, source in ACTION_TIMINGS.items()},
            **{key: value for key, value in snapshot.items() if key.startswith('subtask_')},
            **snapshot,
        }

    def _launch(self, *args):
        self.backend.capture_refresh = bool(self.model_config['inference']['generate_language']
                                           and (self._chunks + 1) % REFRESH_CHUNKS == 0)
        super()._launch(*args)

    def _action_result(self, old, new, runtime):
        if self.pipelined and len(old) and getattr(runtime, 'defer_action_transition', False):
            self.canonical = new
            self._record(cached_actions=len(new))
            return ActionChunk(new, ('qpos',) * len(new), transition=self.transition)
        return super()._action_result(old, new, runtime)

    def _collect(self):
        actions = super()._collect()
        self._chunks += 1
        if self.backend.capture_refresh:
            # Detach the request now. The generator does no model work until next().
            refresh = self.backend.refresh_language()
            self._executor.submit(self._enqueue_refresh, refresh)
        return actions

    def _enqueue_refresh(self, refresh):
        self._refreshes.append(refresh)
        self._record(language_refresh_pending=len(self._refreshes))
        if len(self._refreshes) == 1:
            self._advance_refresh(refresh)

    def _advance_refresh(self, refresh):
        # All model work uses the inherited single GPU worker. A queued action can
        # run after prefill and between batches of up to four language tokens.
        if not self._refreshes or self._refreshes[0] is not refresh:
            return
        try:
            next(refresh)
        except StopIteration:
            with self._metrics_lock:
                self._metrics['language_refresh_completed'] += 1
                self._metrics['language_refresh_error'] = ''
        except Exception as exc:
            self._record(language_refresh_error=f'{type(exc).__name__}: {exc}'[:512])
            logging.getLogger(__name__).exception('language refresh failed')
        else:
            self._executor.submit(self._advance_refresh, refresh)
            return
        self._refreshes.popleft()
        self._record(language_refresh_pending=len(self._refreshes))
        if self._refreshes:
            self._executor.submit(self._advance_refresh, self._refreshes[0])

    def _discard_refreshes(self):
        while self._refreshes:
            self._refreshes.popleft().close()
        self._record(language_refresh_pending=0)

    def _drain(self):
        super()._drain()
        self._executor.submit(self._discard_refreshes).result()

    def reset(self):
        super().reset()
        self._chunks = 0
        self._record(language_refresh_error='', language_refresh_completed=0)
