"""Translate negotiated Baigong joint targets into RC's interleaved 14 columns."""
from math import isclose, isfinite

import numpy as np

from .transport.backend import CAMERAS, MaasError
from .history import CameraHistory

JOINTS = (0, 1, 2, 3, 4, 5, 7, 8, 9, 10, 11, 12)
GRIPPERS = (6, 13)


def layout(fields):
    if fields == ['joint_pos']:
        return 'packed'
    if fields in (['joint_pos', 'gripper'], ['gripper', 'joint_pos']):
        return 'split'
    raise MaasError('unsupported A2 joint/gripper fields')


def matches_hz(value, expected):
    return type(value) in (int, float) and isfinite(value) and isclose(value, expected, rel_tol=1e-6)


class Contract:
    def __init__(self, hello, service):
        requires, provides = hello['requires'], hello['provides']
        self.sizes = requires['images']
        if not isinstance(self.sizes, dict) or not self.sizes or set(self.sizes) - set(CAMERAS.values()):
            raise MaasError('unsupported A2 camera roles')
        for size in self.sizes.values():
            if not isinstance(size, list) or len(size) != 2 or any(type(v) is not int or v <= 0 for v in size):
                raise MaasError('invalid A2 camera dimensions')
        image_bytes = sum(h*w*3 for h, w in self.sizes.values())
        history = requires.get('image_history', {})
        if not isinstance(history, dict) or history.keys() - self.sizes.keys():
            raise MaasError('invalid A2 image_history roles')
        self.history = {}
        for camera, role in CAMERAS.items():
            if role not in history:
                continue
            spec = history[role]
            if not isinstance(spec, dict):
                raise MaasError(f'invalid A2 image_history for {role}')
            count, fps = spec.get('frames'), spec.get('fps')
            if (type(count) is not int or not 1 <= count <= 4096 or
                    type(fps) not in (int, float) or not 0 < fps <= service['expected_control_hz']):
                raise MaasError(f'invalid A2 image_history frames/fps for {role}')
            h, w = self.sizes[role]
            image_bytes += count * h * w * 3
            self.history[camera] = CameraHistory((h, w), count, fps)
        if image_bytes > 64 * 1024**2:
            raise MaasError('A2 camera requirements exceed 64 MiB')
        self.layout = layout(requires['state'])
        if (requires.get('sensors') or layout(provides['fields']) != self.layout
                or provides['space'] != 'joint_pos' or provides.get('mode', 'absolute') != 'absolute'):
            raise MaasError('unsupported A2 state, sensors or action contract')
        self.horizon = provides['horizon']
        if type(self.horizon) is not int or self.horizon < 1:
            raise MaasError('invalid A2 horizon')
        self.hz = provides['control_hz']
        if not matches_hz(self.hz, service['expected_control_hz']):
            raise MaasError('A2 control_hz differs from configured RC frequency')
        self.closed, self.opened = service['gripper_closed'], service['gripper_open']

    @staticmethod
    def copy_camera_frame(images, name):
        # Errors can retain these locals in a traceback until after the SDK unmaps images.
        frame = np.array(images[name], copy=True)
        if frame.ndim != 3 or frame.shape[-1] != 3 or frame.dtype != np.uint8 or not frame.size:
            raise MaasError(f'{name} must be nonempty RGB uint8')
        return frame

    @staticmethod
    def capture_time(images, name):
        try:
            timestamp = images.metadata[name].timestamp
        except (AttributeError, KeyError) as exc:
            raise MaasError(f'{name} requires explicit image capture metadata') from exc
        if type(timestamp) not in (int, float) or not isfinite(timestamp):
            raise MaasError(f'{name} capture timestamp must be finite')
        return timestamp

    def observe_history(self, images):
        for name, sampler in self.history.items():
            sampler.observe(self.capture_time(images, name), lambda: self.copy_camera_frame(images, name))

    def observation(self, qpos, images):
        q = np.asarray(qpos, dtype=np.float32)
        if q.shape != (14,) or not np.isfinite(q).all():
            raise MaasError('expected 14 finite RC joint positions')
        state = {'joint_pos': q}
        if self.layout == 'split':
            opening = (q[list(GRIPPERS)].astype(np.float64) - self.closed) / (self.opened - self.closed)
            state = {'joint_pos': q[list(JOINTS)], 'gripper': np.clip(opening, 0., 1.).astype(np.float32)}
        frames = {}
        for name, role in CAMERAS.items():
            if role in self.sizes:
                frames[role] = self.copy_camera_frame(images, name)
        return state, frames

    def actions(self, reply, seq, observed_at):
        if (reply['type'] != 'actions' or type(reply.get('seq')) is not int or reply['seq'] != seq
                or type(reply.get('t_obs')) not in (int, float) or reply['t_obs'] != observed_at
                or reply.get('space') != 'joint_pos' or reply.get('mode') != 'absolute'
                or not matches_hz(reply.get('control_hz'), self.hz)):
            raise MaasError('mismatched A2 action reply (seq, time, space, mode or control_hz)')
        values = reply['actions']
        fields = {'joint_pos', 'gripper'} if self.layout == 'split' else {'joint_pos'}
        if not isinstance(values, dict) or set(values) != fields:
            raise MaasError('A2 action fields differ from handshake')
        joints = values['joint_pos']
        width = 12 if self.layout == 'split' else 14
        if (not isinstance(joints, np.ndarray) or joints.ndim != 2 or joints.shape[1] != width
                or not 1 <= len(joints) <= self.horizon or joints.dtype.kind != 'f'
                or not np.isfinite(joints).all()):
            raise MaasError('invalid A2 joint action block')
        with np.errstate(over='raise', invalid='raise'):
            if self.layout == 'packed':
                return joints.astype(np.float32, copy=True)
            grippers = values['gripper']
            if (not isinstance(grippers, np.ndarray) or grippers.shape != (len(joints), 2)
                    or grippers.dtype.kind != 'f' or not np.isfinite(grippers).all()
                    or (grippers < 0).any() or (grippers > 1).any()):
                raise MaasError('invalid A2 normalized dual-gripper action block')
            result = np.empty((len(joints), 14), np.float32)
            result[:, JOINTS] = joints
            result[:, GRIPPERS] = self.closed + grippers.astype(np.float64) * (self.opened - self.closed)
            return result
