from io import BytesIO
import struct

import pytest

from rc_connector_sdk import wire as connector
from rc_policy_sdk import wire as policy


class Fragmented(BytesIO):
    def recv(self, size):
        return self.read(min(2, size))


@pytest.mark.parametrize('wire', [policy, connector])
def test_wire_golden_frames(wire):
    payload = '{"x":"中"}'.encode()
    assert wire.encode_message({'x':'中'}) == struct.pack('!I',len(payload)) + payload
    assert wire.receive_message(Fragmented(wire.encode_message({'x': '中'}))) == {'x': '中'}
    for data in (b'{"x":1,"x":2}', b'{"x":1e999}', b'{"x":NaN}', b'{"x":Infinity}', b'[]'):
        with pytest.raises(wire.ProtocolError):
            wire.receive_message(Fragmented(struct.pack('!I', len(data)) + data))
    for size in (0, wire.MAX_MESSAGE_BYTES + 1):
        with pytest.raises(wire.ProtocolError):
            wire.receive_message(Fragmented(struct.pack('!I', size)))
    with pytest.raises(EOFError):
        wire.receive_message(Fragmented(struct.pack('!I', 3) + b'{}'))
