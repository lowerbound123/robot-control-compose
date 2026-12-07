"""Bounded JSON serialization without transport dependencies."""
import json
import struct

MAX_MESSAGE_BYTES = 4 * 1024 * 1024


class ProtocolError(ValueError):
    pass


def encode_message(message: dict) -> bytes:
    if not isinstance(message, dict):
        raise ProtocolError("message must be an object")
    try:
        payload = json.dumps(message, allow_nan=False, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError, RecursionError) as exc:
        raise ProtocolError(f"message must contain finite JSON values: {exc}") from exc
    if not payload or len(payload) > MAX_MESSAGE_BYTES:
        raise ProtocolError(f"message exceeds {MAX_MESSAGE_BYTES} bytes")
    return struct.pack("!I", len(payload)) + payload



def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ProtocolError(f"duplicate JSON key: {key}")
        result[key] = value
    return result
