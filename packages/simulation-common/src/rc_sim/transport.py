"""Local IPC. Image handles cross mount namespaces; pixels never traverse the socket."""

import mmap
import os
import socket
import fcntl
import uuid

import numpy as np
import posix_ipc

from rc_connector_sdk.wire import receive_message, send_message

MAX_BYTES = 128 * 1024 * 1024


def send_fd(sock, fd):
    if socket.send_fds(sock, [b"F"], [fd]) != 1:
        raise OSError("failed to send file descriptor")


def receive_fd(sock):
    marker, fds, flags, _ = socket.recv_fds(sock, 1, 1)
    if len(fds) != 1 or marker != b"F" or flags & socket.MSG_CTRUNC:
        for fd in fds:
            os.close(fd)
        raise OSError("invalid file descriptor")
    os.set_inheritable(fds[0], False)
    return fds[0]


class Snapshots:
    """One-shot, unlinked POSIX segments. Quarantine after a lost release, never overwrite."""

    def __init__(self):
        self.leases = {}

    def publish(self, conn, session, frames):
        metadata = {}
        total = 0
        for name, frame in frames.items():
            image = frame["image"]
            if image.dtype != np.uint8 or image.ndim != 3 or image.shape[2] != 3 or not image.size:
                raise ValueError("expected non-empty RGB8")
            metadata[name] = dict(
                sequence=frame["sequence"],
                timestamp=frame["timestamp"],
                received=frame["received"],
                shape=list(image.shape),
                offset=total,
            )
            total += image.nbytes
        if (
            not total
            or len(self.leases) >= 8
            or total + sum(item[2] for item in self.leases.values()) > MAX_BYTES
        ):
            raise RuntimeError("simulation snapshot capacity exceeded")
        lease = uuid.uuid4().hex
        obj = posix_ipc.SharedMemory("/sim" + lease[:18], posix_ipc.O_CREX, mode=0o600, size=total)
        try:
            if hasattr(os, "posix_fallocate"):
                os.posix_fallocate(obj.fd, 0, total)
            with mmap.mmap(obj.fd, total, access=mmap.ACCESS_WRITE) as buf:
                for frame in frames.values():
                    buf.write(memoryview(np.ascontiguousarray(frame["image"])).cast("B"))
            ro = posix_ipc.SharedMemory(obj.name, read_only=True)
        finally:
            obj.close_fd()
            obj.unlink()
        self.leases[lease] = session, ro, total
        send_message(conn, dict(lease=lease, metadata=metadata, size=total))
        send_fd(conn, ro.fd)

    def release(self, session, lease):
        entry = self.leases.get(lease)
        if entry and entry[0] == session:
            self.leases.pop(lease)[1].close_fd()


def images(conn, cameras):
    send_message(conn, dict(op="images", cameras=list(cameras)))
    info = receive_message(conn)
    if "error" in info:
        raise RuntimeError(info["error"])
    fd = receive_fd(conn)
    try:
        size = info["size"]
        if (fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE) != os.O_RDONLY:
            raise ValueError("simulation image descriptor must be read only")
        # Darwin rounds shm objects up to a whole page. Map only the declared payload.
        if (
            not 0 < size <= MAX_BYTES
            or not size <= os.fstat(fd).st_size < size + mmap.PAGESIZE
            or set(info["metadata"]) != set(cameras)
        ):
            raise ValueError("inconsistent simulation image descriptor")
        frames = {}
        with mmap.mmap(fd, size, access=mmap.ACCESS_READ) as mapping:
            end = 0
            for camera, meta in info["metadata"].items():
                h, w, channels = meta["shape"]
                offset = meta["offset"]
                if not (h > 0 and w > 0 and channels == 3 and end == offset <= size - h * w * 3):
                    raise ValueError("invalid simulation frame extent")
                end += h * w * 3
                pixels = np.ndarray((h, w, 3), np.uint8, buffer=mapping, offset=offset).copy()
                pixels.flags.writeable = False
                frames[camera] = dict(
                    image=pixels,
                    valid=True,
                    error=None,
                    **{k: meta[k] for k in ("timestamp", "received", "sequence")},
                )
            if end != size:
                raise ValueError("incomplete frame descriptor")
        return {"frames": frames}
    finally:
        os.close(fd)
        send_message(conn, dict(op="release", lease=info["lease"]))
        if receive_message(conn) != {"released": info["lease"]}:
            raise RuntimeError("simulation lease release unconfirmed")
