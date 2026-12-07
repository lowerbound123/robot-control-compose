from types import SimpleNamespace
import threading
import numpy as np
from pathlib import Path
import json

from contract_case import checkpoint


class Backend:
    chunk_size = 50
    history_slot_count = 32
    history_slot_stride = 15

    def __init__(self):
        self.calls = []
        self.events = []
        self.gate = threading.Event()
        self.gate.set()
        self.started = threading.Event()
        self.output = np.zeros((50, 14), np.float32)
        self.output[:, [6, 13]] = -1
        self.error = None

    def load(self): self.events.append(('load', threading.get_ident()))
    def warmup(self): self.events.append(('warmup', threading.get_ident()))
    def reset_context(self): self.events.append(('reset', threading.get_ident()))
    def close(self): self.events.append(('close', threading.get_ident()))
    def resize_history(self, image): return image.copy()

    def predict(self, qpos, images, instruction, contexts):
        self.calls.append((qpos, images, instruction, contexts))
        self.events.append(('predict', threading.get_ident()))
        self.started.set()
        assert self.gate.wait(3), 'test gate timed out'
        if self.error:
            raise self.error
        return self.output.copy(), {'prefix_ms': 1.0, 'denoise_ms': 2.0}

def config(x=25, pipelined=False, timeout=2):
    return {'runtime': {'instruction': 'untangle'},
            'execution': {'replan_every_actions': x, 'pipelined': pipelined, 'inference_timeout_s': timeout},
            'history': {'enabled': True}}

def frames(value=0):
    return {name: np.full((2, 3, 3), value, np.uint8) for name in ('head', 'left_wrist', 'right_wrist')}

def step(policy, remaining, count, *, image=None, epoch=1):
    return policy.step({'qpos': np.arange(14, dtype=np.float32)}, remaining,
                       frames(count % 256) if image is None else image,
                       runtime=SimpleNamespace(consumed_actions=count, control_epoch=epoch))


def model_file(directory, *, x=25, pipelined=False, robot_type='arx_acone'):
    directory = Path(directory)
    checkpoint(directory / 'weights', robot_type=robot_type)
    path = directory / 'model.json'
    path.write_text(json.dumps({'model': {'checkpoint': 'weights'}, 'runtime': {'instruction': 'untangle'},
                               'execution': {'replan_every_actions': x, 'pipelined': pipelined}}))
    return path
