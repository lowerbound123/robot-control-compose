"""Per-camera RGB history sampled by capture time, independently of inference."""
from collections import deque
from math import floor
from threading import Lock

from rc_internvla_maas.images import resize_rgb


class CameraHistory:
    def __init__(self, size, frames, fps):
        self.size = size
        self.frames = frames
        self.fps = fps
        self._samples = deque(maxlen=frames)
        self._lock = Lock()

    def clear(self):
        with self._lock:
            self._samples.clear()

    def _remember(self, slot, image):
        if self._samples and slot <= self._samples[-1][0]:
            return
        frame = resize_rgb(image, self.size)
        # resize_rgb can return the borrowed input unchanged.
        self._samples.append((slot, frame.copy() if frame is image else frame))

    def observe(self, timestamp, image):
        with self._lock:
            self._remember(floor(timestamp * self.fps), image)

    def window(self, timestamp, current):
        """Return oldest to newest, ending with this request's own resized image."""
        slot = floor(timestamp * self.fps)
        with self._lock:
            self._remember(slot, current)
            samples = {i: frame for i, frame in self._samples if slot - self.frames < i < slot}
        # Left-pad a new episode with its first available frame. A missed slot
        # within this window holds the preceding sample.
        previous = next(iter(samples.values()), current)
        result = []
        for index in range(slot - self.frames + 1, slot):
            previous = samples.get(index, previous)
            result.append(previous)
        result.append(current)
        return result
