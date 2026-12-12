"""Synthetic recording samples, images and stored rows."""
import json
import struct
import zlib

import numpy as np


def rows(path):
    return [json.loads(text) for text in path.read_text().splitlines()]


def sample(number=0):
    return {'sample_id': number, 'timestamp_ns': 100 + number, 'monotonic_ns': 200 + number,
            'scheduled_ns': 200 + number, 'frames': {}, 'controls': {}, 'missed': False,
            'state': {'qpos': list(range(14)), 'eef': [n + .5 for n in range(14)]}}


def frame(value, shape=(7, 9, 3)):
    pixels = np.full(shape, value, np.uint8)
    return {'image': pixels, 'valid': True, 'sequence': value, 'timestamp': float(value)}


def png(color, width=8, height=6):
    def chunk(kind, data):
        return (struct.pack('>I', len(data)) + kind + data
                + struct.pack('>I', zlib.crc32(kind + data)))
    pixels = b''.join(b'\0' + bytes(color) * width for _ in range(height))
    return (b'\x89PNG\r\n\x1a\n'
            + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(pixels)) + chunk(b'IEND', b''))
