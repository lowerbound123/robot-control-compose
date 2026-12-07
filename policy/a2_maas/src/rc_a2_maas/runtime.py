"""Consume-indexed observations and RC action semantics for a remote A2 session."""
from collections import deque
import io
import threading
import time

import numpy as np
from rc_policy_sdk.actions import ActionChunk, normalize_actions
from rc_policy_sdk import BasePolicy, PolicyCapabilities

from .configuration import DEFAULTS, configure_candidate, gripper_rules, transition, validate_config
from .gripper import process_grippers
from .protocol import CAMERAS, MAX_BYTES, remaining
from .session import Session


def rgb(value):
    array = np.asarray(value)
    if array.dtype != np.uint8 or array.ndim != 3 or array.shape[-1] != 3 or not array.size:
        raise ValueError('expected a nonempty RGB uint8 HWC camera image')
    return array


def jpeg(value, quality):
    from PIL import Image
    with io.BytesIO() as out:
        Image.fromarray(rgb(value)).save(out, 'JPEG', quality=quality)
        return out.getvalue()


class HeadHistory:
    """Store one detached image per observation, even when the consume counter jumps."""
    def __init__(self, count, stride):
        self.count, self.stride = count, stride
        self.reset()

    def reset(self):
        self.frames = deque()
        self.origin = self.consumed = None
        self.tick = 0
        self.epoch = self.version = -1

    def update(self, images, runtime, enabled, quality):
        count, epoch = runtime.consumed_actions, runtime.control_epoch
        version = runtime.config_version
        if epoch < self.epoch or version < self.version:
            raise RuntimeError('A2 observation epoch or config version moved backwards')
        self.epoch, self.version = epoch, version
        if self.origin is None:
            self.origin = self.consumed = count
        if count <= self.consumed:
            return
        # Each range has the same head observation. The stop index is exclusive.
        current_head = None
        if enabled:
            start, stop = self.tick, count - self.origin
            current_head = jpeg(images['head'], quality)
            self.frames.append((start, stop, current_head))
            earliest = stop - self.count * self.stride - 1
            while self.frames and self.frames[0][1] <= earliest:
                self.frames.popleft()
            self.tick = stop
        self.consumed = count
        return current_head

    def snapshot(self, consumed):
        tick = max(0, consumed - self.origin)
        if not self.frames:
            return []
        first = max(self.frames[0][0], self.tick - self.count * self.stride - 1, 0)
        # Match range(tick - count*stride, tick, stride) at this request's tick.
        index = max(tick - self.count * self.stride, first + (tick - first) % self.stride)
        selected = []
        size = 0
        for _, stop, image in self.frames:
            while index < min(stop, tick):
                size += len(image)
                if size > MAX_BYTES:
                    raise ValueError('selected A2 history exceeds 64 MiB')
                selected.append((index, image))
                index += self.stride
            if index >= tick:
                break
        return selected


EMPTY_SERVER = dict(server_inference_ms=0., subtask='', language_refresh_completed=0,
                    language_refresh_pending=0, language_refresh_error='')


class RemotePolicy(BasePolicy):
    capabilities = PolicyCapabilities(observe=True, monitor=True, configure=True, resume=True)

    def __init__(self, *, session_factory=None):
        self._session_factory = session_factory
        self.session = self.history = None
        self._request_lock = threading.Lock()
        self._history_lock = threading.Lock()
        self._metrics_lock = threading.Lock()
        self._metrics = {}
        self._state = 'new'

    def validate_config(self, candidate, *, policy_root):
        validate_config(candidate)

    def initialize(self, config, *, services):
        super().initialize(config, services=services)
        validate_config(config)
        p = DEFAULTS | config['params']
        self.session = (self._session_factory or Session)(p)
        self.history = HeadHistory(self.session.slot_count, self.session.slot_stride)
        self._history_lock = threading.Lock()
        # Lifecycle barriers and predictions are ordered on one connection. Observation
        # and monitor run independently while the inference callback awaits its reply.
        self._request_lock = threading.Lock()
        self._metrics_lock = threading.Lock()
        self._state = 'ready'
        self._last_step = None
        self._task = p['task']
        self._metrics = dict(EMPTY_SERVER, context_state='ready', robot_type=p['robot_type'],
                             history_slot_count=self.history.count, history_slot_stride=self.history.stride,
                             generation=0, seq=0, chunk_size=50, inference_count=0, pending=0,
                             history_tick=0, consumed_actions=0, context_slots=0, last_error='',
                             predict_ms=0., request_roundtrip_ms=0., jpeg_ms=0., image_bytes=0, cached_actions=0)

    def _record(self, **values):
        with self._metrics_lock:
            self._metrics.update(values)

    def monitor(self):
        with self._metrics_lock:
            return dict(self._metrics)

    def observe(self, state, images, *, call):
        with self._history_lock:
            if self._state != 'ready':
                return
            self._observe(images, call)

    def _observe(self, images, runtime):
        p = self.policy_config['params']
        current_head = self.history.update(images, runtime, p.get('history_enabled', True), p.get('jpeg_quality', 85))
        self._record(consumed_actions=self.history.consumed, history_tick=self.history.tick)
        return current_head

    def _check(self):
        if self._state != 'ready':
            raise RuntimeError('A2 session is ' + self._state + ': ' + self.monitor()['last_error'])

    def _fail(self, exc):
        self._state = 'failed'
        self._record(context_state='failed', pending=0, last_error=f'{type(exc).__name__}: {exc}'[:512])
        self.session.close()

    def step(self, state, action_chunk, images, *, call):
        with self._request_lock:
            self._check()
            try:
                return self.make_result(self._step(state, action_chunk, images, call))
            except Exception as exc:
                self._fail(exc)
                raise

    def _step(self, state, chunk, images, runtime):
        p = DEFAULTS | self.policy_config['params']
        if p['task'] != self._task:
            # A switch-task update_config becomes visible at this callback boundary.
            self._lifecycle('reset')
            chunk = []
        old = normalize_actions(chunk, 'qpos', allow_empty=True).actions
        count = runtime.consumed_actions
        start = time.monotonic()
        deadline = start + p['inference_timeout_s']
        with self._history_lock:
            if self._last_step is not None and count < self._last_step:
                raise ValueError('A2 inference consume counter moved backwards')
            current_head = self._observe(images, runtime)
            self._last_step = count
            if len(old) > 50 - p['replan_every_actions']:
                self._record(cached_actions=len(old))
                return chunk
            selected = self.history.snapshot(count) if p['history_enabled'] else []
        qpos = np.asarray(state['qpos'], dtype=np.float32)
        if qpos.shape != (14,) or not np.isfinite(qpos).all():
            raise ValueError('A2 qpos must be a finite vector of length 14')
        self._record(pending=1, context_slots=len(selected), last_submission_actions=count)
        current = {name: (current_head if name == 'head' and current_head is not None
                          else jpeg(images[name], p['jpeg_quality'])) for name in CAMERAS}
        history = [{'index': index, 'jpeg': data} for index, data in selected]
        image_bytes = sum(map(len, current.values())) + sum(len(item['jpeg']) for item in history)
        self._record(jpeg_ms=(time.monotonic()-start)*1000, image_bytes=image_bytes)
        if image_bytes > MAX_BYTES:
            raise ValueError('A2 image payload exceeds 64 MiB')
        remaining(deadline)
        prediction, metrics = self.session.predict(dict(task=p['task'], qpos=qpos.tolist(),
                                                        images=current, history=history), deadline)
        remaining(deadline)
        new = process_grippers(prediction, **gripper_rules(p))
        if p['pipelined'] and len(old):
            blend = transition(p)
            if runtime.defer_action_transition:
                result = ActionChunk(new, ('qpos',) * len(new), transition=blend)
            else:
                result = blend.apply(old, new)
        else:
            result = new
        remaining(deadline)
        size = len(result.actions) if isinstance(result, ActionChunk) else len(result)
        self._record(**metrics, pending=0, seq=self.session.seq, cached_actions=size,
                     inference_count=self._metrics['inference_count'] + 1,
                     predict_ms=(time.monotonic()-start)*1000)
        return result

    def _lifecycle(self, op):
        params = DEFAULTS | self.policy_config['params']
        self.session.lifecycle(op, time.monotonic() + params['inference_timeout_s'])
        if op == 'reset':
            with self._history_lock:
                self.history.reset()
                self._last_step = None
                self._task = params['task']
                self._record(**EMPTY_SERVER, history_tick=0, consumed_actions=0, context_slots=0)
        self._record(seq=self.session.seq, generation=self.session.generation,
                     language_refresh_pending=0, cached_actions=0)

    def _change(self, op):
        with self._request_lock:
            self._check()
            try:
                self._lifecycle(op)
            except Exception as exc:
                self._fail(exc)
                raise

    def resume(self):
        self._change('resume')

    def reset(self):
        self._change('reset')

    def close(self):
        BasePolicy.close(self)
        with self._request_lock:
            if self._state == 'closed':
                return
            self._state = 'closed'
            try:
                if self.session is not None:
                    self.session.close()
            finally:
                with self._history_lock:
                    if self.history is not None:
                        self.history.reset()
                self._record(context_state='closed', pending=0)

    def configure(self, candidate, key, raw_value, callback):
        configure_candidate(candidate, key, raw_value, callback)

    def switch_task(self, task):
        if not isinstance(task, str) or not task.strip():
            raise ValueError('task must be nonempty')
        return {'params.task': task}
