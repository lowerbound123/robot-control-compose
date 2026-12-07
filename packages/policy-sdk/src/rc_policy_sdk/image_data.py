"""Read-only NumPy images and acquisition metadata, without IPC imports."""
from collections.abc import Mapping
from dataclasses import dataclass
import math
from numbers import Real
from types import MappingProxyType
import numpy as np


@dataclass(frozen=True)
class ImageMetadata:
    timestamp: float
    shape: tuple
    dtype: str

    def __post_init__(self):
        if isinstance(self.timestamp, bool) or not isinstance(self.timestamp, Real) or not math.isfinite(self.timestamp):
            raise ValueError('image acquisition timestamp must be finite')
        shape = tuple(self.shape)
        if len(shape) not in (2, 3) or any(type(size) is not int or size <= 0 for size in shape):
            raise ValueError('image shape must be positive 2D or 3D dimensions')
        if not isinstance(self.dtype, str) or np.dtype(self.dtype).kind not in 'buif':
            raise ValueError('image dtype must be boolean, integer or floating point')
        object.__setattr__(self, 'timestamp', float(self.timestamp))
        object.__setattr__(self, 'shape', shape)
        object.__setattr__(self, 'dtype', str(np.dtype(self.dtype)))


class PolicyImages(Mapping):
    def __init__(self, frames, metadata):
        # A host adapter may supply its original mutable mapping. Closing that
        # mapping clears these references before checking for leaked views.
        if set(frames) != set(metadata):
            raise ValueError('image metadata must match camera names')
        for name, frame in frames.items():
            info = metadata[name]
            if (not isinstance(name, str) or not name or not isinstance(frame, np.ndarray)
                    or frame.flags.writeable or not isinstance(info, ImageMetadata)
                    or tuple(frame.shape) != info.shape or str(frame.dtype) != info.dtype):
                raise ValueError('images require read-only arrays with matching metadata')
        self._frames = frames
        self.metadata = MappingProxyType(dict(metadata))

    @classmethod
    def from_arrays(cls, frames, *, timestamps=None, copy=True):
        if type(copy) is not bool:
            raise TypeError('copy must be boolean')
        timestamps = {} if timestamps is None else timestamps
        if set(frames) != set(timestamps):
            raise ValueError('provide an acquisition timestamp for every camera')
        owned, metadata = {}, {}
        for name, frame in frames.items():
            array = np.array(frame, copy=True) if copy else np.asarray(frame).view()
            if array.dtype.kind not in 'buif' or array.ndim not in (2, 3) or not all(array.shape):
                raise ValueError('images must be nonempty 2D or 3D numeric arrays')
            array.flags.writeable = False
            owned[name] = array
            metadata[name] = ImageMetadata(timestamps[name], array.shape, str(array.dtype))
        return cls(owned, metadata)

    def __getitem__(self, name):
        return self._frames[name]

    def __iter__(self):
        return iter(self._frames)

    def __len__(self):
        return len(self._frames)
