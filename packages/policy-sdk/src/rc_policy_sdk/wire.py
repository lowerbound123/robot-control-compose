"""Bounded, finite JSON messages framed with a network-order uint32 length."""

import json
import socket
import struct

from .serialization import MAX_MESSAGE_BYTES, ProtocolError, encode_message, _object


def send_message(connection: socket.socket, message: dict) -> None:
    connection.sendall(encode_message(message))


def _read_exact(connection, length):
    parts = bytearray()
    while len(parts) < length:
        data = connection.recv(length - len(parts))
        if not data:
            raise EOFError("policy connection closed during frame")
        parts.extend(data)
    return bytes(parts)



def _constant(value):
    raise ProtocolError(f"nonfinite JSON value: {value}")


def receive_message(connection: socket.socket) -> dict:
    size = struct.unpack("!I", _read_exact(connection, 4))[0]
    if not size or size > MAX_MESSAGE_BYTES:
        raise ProtocolError(f"invalid message length {size}")
    try:
        result = json.loads(_read_exact(connection, size), parse_constant=_constant, object_pairs_hook=_object)
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise ProtocolError(f"invalid JSON: {exc}") from exc
    if not isinstance(result, dict):
        raise ProtocolError("message must be an object")
    # JSON numbers such as 1e999 also overflow, without triggering parse_constant.
    encode_message(result)
    return result
