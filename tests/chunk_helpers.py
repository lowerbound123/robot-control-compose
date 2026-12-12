"""Small in-memory model used by scheduling tests, with no policy imports."""
import threading
from types import SimpleNamespace

import numpy as np


class Model:
    chunk_size = 50

    def __init__(self):
        self.calls = []
        self.events = []
        self.gate = threading.Event()
        self.gate.set()
        self.started = threading.Event()
        self.output = np.zeros((50, 14), np.float32)
        self.error = None

    def load(self): self.events.append(('load', threading.get_ident()))
    def warmup(self): self.events.append(('warmup', threading.get_ident()))
    def reset_context(self): self.events.append(('reset', threading.get_ident()))
    def close(self): self.events.append(('close', threading.get_ident()))

    def predict(self, qpos, images, instruction):
        self.calls.append((qpos, images, instruction))
        self.events.append(('predict', threading.get_ident()))
        self.started.set()
        assert self.gate.wait(3), 'test inference gate timed out'
        if self.error:
            raise self.error
        return self.output.copy()


def metadata(count, epoch=1):
    return SimpleNamespace(consumed_actions=count, control_epoch=epoch)


def images():
    return {name: np.zeros((2, 2, 3), np.uint8) for name in ('head', 'left_wrist', 'right_wrist')}
