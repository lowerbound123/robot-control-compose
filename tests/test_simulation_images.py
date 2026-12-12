import os
import socket

import numpy as np
import pytest

from rc_connector_sdk.wire import receive_message
from rc_sim.transport import Snapshots, receive_fd


def test_borrow_is_read_only_and_disconnect_does_not_release():
    a, b = socket.socketpair()
    pool = Snapshots()
    with a, b:
        data = np.full((10, 11, 3), 41, dtype=np.uint8)
        frames = {"head": dict(sequence=3, timestamp=6.0, received=5.0, image=data)}
        pool.publish(a, "one", frames)
        result = receive_message(b)
        fd = receive_fd(b)
        try:
            import mmap

            with mmap.mmap(fd, data.nbytes, access=mmap.ACCESS_READ) as buf:
                data[:] = 0
                assert buf[0] == 41
                with pytest.raises((PermissionError, OSError)):
                    mmap.mmap(fd, data.nbytes, access=mmap.ACCESS_WRITE)
        finally:
            os.close(fd)
    lease = result["lease"]
    pool.release("wrong", lease)
    assert lease in pool.leases
    pool.release("one", lease)
    pool.release("one", lease)
    assert not pool.leases


def test_no_shared_snapshots_for_feedback_only(tmp_path):
    from rc_sim.bridge import Bridge
    from simulation_helpers import geometry
    from simulation_stub import Engine

    spec = dict(geometry(tmp_path), engine="mujoco", digest="test")
    engine = Engine(tmp_path, spec, 120)
    bridge = Bridge(engine, spec, tmp_path / "unused")
    try:
        bridge.tick()
        assert bridge.frames and not bridge.pool.leases
        before = bridge.frames["head"]["sequence"]
        bridge.next_render = float("inf")
        bridge.tick()
        assert bridge.frames["head"]["sequence"] == before and len(bridge.history) == 2
        bridge.before_step()
        bridge.after_step({})
        assert len(bridge.history) == 2
    finally:
        bridge.listener.close()
