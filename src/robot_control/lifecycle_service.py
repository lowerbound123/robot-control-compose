"""One-shot, deadline-bound stage exchanges with the single control writer."""
from concurrent.futures import Future, TimeoutError as FutureTimeout
from contextlib import contextmanager
import time
import uuid

from .lifecycle_types import Stage


@contextmanager
def deadline_lock(lock, deadline):
    if not lock.acquire(timeout=max(0., deadline - time.monotonic())):
        raise TimeoutError('lock acquisition deadline exceeded')
    try:
        yield
    finally:
        lock.release()


class StagePort:
    def __init__(self, events, wake):
        self.events = events
        self.wake = wake

    def exchange(self, request, expected, intent, cancel, *, deadline=None):
        deadline = min(deadline or request.deadline, request.deadline)
        stage = Stage(request, uuid.uuid4().hex, expected, intent, Future())
        self.events.put(stage)
        self.wake.set()
        while True:
            left = deadline - time.monotonic()
            if left <= 0 or cancel.is_set():
                if stage.reply.cancel():
                    if left <= 0:
                        raise TimeoutError('lifecycle stage deadline exceeded')
                    raise RuntimeError('lifecycle stage cancelled')
                # Claimed by the single writer. Its nonblocking commit decides
                # ownership before the lifecycle worker can discard resources.
                ack = stage.reply.result()
                break
            try:
                ack = stage.reply.result(timeout=min(left, .05))
                break
            except FutureTimeout:
                continue
        if (ack.request_id, ack.phase_id) != (request.request_id, stage.phase_id):
            raise RuntimeError('lifecycle stage acknowledgement differs')
        if ack.error:
            raise RuntimeError(ack.error)
        return ack.prepared
