"""Transport-independent service contracts for one policy context."""
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from .context import PolicyIdentity


class UnsupportedCapabilityError(RuntimeError):
    pass


class GlobalStateService(Protocol):
    def snapshot(self): ...
    def patch(self, values, delete=(), expected_version=None): ...


class EventService(Protocol):
    def emit(self, event) -> str: ...


class LogService(Protocol):
    def log_table(self, output, level='info') -> bool: ...


class ImageLeaseService(Protocol):
    supported: bool
    def descriptors(self, images): ...
    def register_remote(self, *args, **kwargs): ...
    def update_remote(self, *args, **kwargs): ...
    def retain_remote(self, *args, **kwargs): ...
    def release_images(self, *args, **kwargs): ...


@dataclass
class PolicyServices:
    identity: PolicyIdentity
    policy_root: Path
    globals: GlobalStateService
    events: EventService
    logs: LogService
    image_leases: ImageLeaseService
    config_version: int = 1

    def close(self):
        """Implementations revoke this binding after the policy closes."""
        raise NotImplementedError
