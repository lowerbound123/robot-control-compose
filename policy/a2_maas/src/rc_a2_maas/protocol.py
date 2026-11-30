"""Wire checks for a single A2 MaaS v1 connection."""
import math
import time

import numpy as np

PROTOCOL = 'a2-maas/1'
MAX_BYTES = 64 * 1024 * 1024
CAMERAS = ('head', 'left_wrist', 'right_wrist')


def remaining(deadline):
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise TimeoutError('A2 MaaS request exceeded its deadline')
    return seconds


def counter(value, expected=None):
    return type(value) is int and value >= 0 and (expected is None or value == expected)


def validate_ready(msg, robot):
    if (msg.get('type') != 'ready' or msg.get('protocol') != PROTOCOL or msg.get('robot_type') != robot
            or msg.get('action_space') != 'absolute_qpos' or not counter(msg.get('generation'), 0)
            or not counter(msg.get('chunk_size'), 50) or not counter(msg.get('action_dim'), 14)):
        raise ValueError('incompatible A2 MaaS ready response')
    geometry = (msg.get('history_slot_count'), msg.get('history_slot_stride'))
    if any(type(v) is not int or v < 1 for v in geometry):
        raise ValueError('invalid A2 history geometry')
    return geometry


def decode_actions(data):
    if type(data) is not bytes or len(data) != 50 * 14 * 4:
        raise ValueError('actions must be a 2800-byte float32 binary block')
    values = np.frombuffer(data, dtype='<f4').reshape(50, 14)
    if not np.isfinite(values).all():
        raise ValueError('nonfinite A2 action')
    return values


def monitor_values(data):
    if not isinstance(data, dict):
        raise ValueError('missing A2 server monitor')
    ms = data.get('server_inference_ms')
    if type(ms) not in (int, float) or not math.isfinite(ms) or ms < 0:
        raise ValueError('invalid server_inference_ms')
    result = {'server_inference_ms': float(ms)}
    for key in ('language_refresh_completed', 'language_refresh_pending'):
        if not counter(data.get(key)):
            raise ValueError('invalid ' + key)
        result[key] = data[key]
    for key in ('subtask', 'language_refresh_error'):
        if not isinstance(data.get(key), str):
            raise ValueError('invalid ' + key)
        result[key] = data[key][:512]
    return result


def response_map(raw):
    import msgpack
    if type(raw) is not bytes or len(raw) > MAX_BYTES:
        raise ValueError('A2 requires a binary MessagePack frame within 64 MiB')

    def mapping(pairs):
        result = {}
        for key, value in pairs:
            if type(key) is not str or key in result:
                raise ValueError('A2 requires unique string keys')
            result[key] = value
        return result

    msg = msgpack.unpackb(raw, raw=False, object_pairs_hook=mapping)
    if type(msg) is not dict:
        raise ValueError('A2 response must be a map')
    if msg.get('type') == 'error':
        raise RuntimeError('A2 MaaS: ' + str(msg.get('message', 'service error'))[:512])
    return msg
