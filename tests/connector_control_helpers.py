"""Control receipts, delayed publication and connection profiles."""
import json
import threading
import time
from collections import deque

import numpy as np


def delayed_robot(monkeypatch, robot):
    submitted, receipts = [], deque()
    robot.asynchronous = True
    original_close = robot.close
    robot.close = lambda **kwargs: original_close()
    def execute(values, mode='qpos'):
        submitted.append((len(submitted) + 1, np.asarray(values).copy(), threading.current_thread().name))
        return len(submitted)
    def poll():
        result = list(receipts)
        receipts.clear()
        return result
    monkeypatch.setattr(robot, 'execute', execute)
    robot.poll_results = poll
    return submitted, receipts


def receipt(identity, success=True):
    return {'id': identity, 'success': success, 'arms': {'left': 'published', 'right': 'published' if success else 'unknown'},
            'error': None if success else 'injected failure', 'events': [], 'feedback_watermarks': {}}


def profile(rc, name='second', position=.2, *, source='mock'):
    folder = rc.root / rc.config.get('robot_profiles_directory', 'robots')
    folder.mkdir(parents=True, exist_ok=True)
    device = folder / (name + '-device.json')
    device.write_text(json.dumps(dict(initial_qpos=[position]*14,
                                      initial_epos=[position]*14, image_size=[12, 16])))
    (folder / (name + '.yaml')).write_text(json.dumps(dict(connector='body', source=source, config=str(device))))
    return name


def connector_profile(rc, name='second', position=.4):
    folder = rc.root / 'robots'
    folder.mkdir(exist_ok=True)
    device = folder / (name + '.device.json')
    device.write_text(json.dumps({'initial_qpos': [position] * 14, 'image_size': [12, 16]}))
    (folder / (name + '.yaml')).write_text(json.dumps({'connector': 'body', 'source': 'mock', 'config': str(device)}))
    return name, device


def target(value):
    return {'left': {'mode': 'qpos', 'values': [float(value)] * 7}}


def results(client, count):
    received = []
    deadline = time.monotonic() + 3
    while len(received) < count:
        received.extend(client.poll_results())
        assert time.monotonic() < deadline
        time.sleep(.002)
    return received
