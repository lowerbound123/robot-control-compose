"""Versioned, finite JSON documents emitted by a policy context."""
from dataclasses import dataclass
import json
from typing import Literal

from .serialization import encode_message


@dataclass(frozen=True)
class PolicyEvent:
    schema_version: int
    namespace: str
    event: str
    request_id: str | None
    phase: Literal['begin', 'result', 'end', 'info']
    payload: dict

    def document(self) -> dict:
        """Validate the envelope and detach every mutable payload value."""
        if type(self.schema_version) is not int or self.schema_version != 1:
            raise ValueError('unsupported policy event schema_version')
        for name in ('namespace', 'event'):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip() or len(value) > 256:
                raise ValueError(f'invalid policy event {name}')
        if self.phase not in ('begin', 'result', 'end', 'info'):
            raise ValueError('invalid policy event phase')
        if self.request_id is not None and (
                not isinstance(self.request_id, str) or not self.request_id or len(self.request_id) > 256):
            raise ValueError('invalid policy event request_id')
        if not isinstance(self.payload, dict):
            raise ValueError('policy event payload must be a JSON object')
        encoded = encode_message(vars(self))
        # JSON serialization accepts numeric dict keys by coercion. Prevent
        # silently changing keys (or collapsing 1 and "1") in the snapshot.
        pending = [self.payload]
        while pending:
            value = pending.pop()
            if isinstance(value, dict):
                if not all(isinstance(key, str) for key in value):
                    raise ValueError('policy event object keys must be strings')
                pending.extend(value.values())
            elif isinstance(value, (tuple, list)):
                pending.extend(value)
        return json.loads(encoded[4:])
