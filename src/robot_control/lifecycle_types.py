"""Immutable deployment messages. Worker/connector handles transfer by identity."""
from __future__ import annotations

from concurrent.futures import Future
from dataclasses import dataclass
import copy
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from .config import PolicyRecord
    from .process import PolicyProcess
    from .chain_process import ChainProcess
    from .connector import ConnectorRobot


@dataclass(frozen=True)
class ControlFence:
    run_id: str
    control_epoch: int
    generation: int


@dataclass(frozen=True)
class MemberBinding:
    instance_id: str
    context_id: str | None
    config_version: int | None


@dataclass(frozen=True)
class DeploymentRequest:
    request_id: int
    public_operation_id: str | None
    origin: str
    kind: str
    source: ControlFence
    deadline: float
    members: tuple[MemberBinding, ...]


@dataclass(frozen=True)
class PrepareGroup:
    pass


@dataclass(frozen=True)
class ReadyGroup:
    worker: PolicyProcess | ChainProcess
    record: PolicyRecord

    def __post_init__(self):
        object.__setattr__(self, 'record', copy.deepcopy(self.record))


@dataclass(frozen=True)
class ConnectorPrepare:
    members: tuple[str, ...]


@dataclass(frozen=True)
class ConnectorDisconnect:
    pass


@dataclass(frozen=True)
class ConnectorConnect:
    robot: ConnectorRobot
    qpos: tuple[float, ...]


@dataclass(frozen=True)
class StageAck:
    request_id: int
    phase_id: str
    prepared: ControlFence | None
    error: str | None = None


@dataclass(frozen=True)
class Stage:
    request: DeploymentRequest
    phase_id: str
    expected: ControlFence
    intent: PrepareGroup | ReadyGroup | ConnectorPrepare | ConnectorDisconnect | ConnectorConnect
    reply: Future

    def claim(self):
        return self.reply.set_running_or_notify_cancel()

    def accept(self, fence):
        self.reply.set_result(StageAck(self.request.request_id, self.phase_id, fence))

    def reject(self, error):
        self.reply.set_result(StageAck(self.request.request_id, self.phase_id, None, error))


@dataclass(frozen=True)
class DeploymentResult:
    request: DeploymentRequest
    prepared: ControlFence | None
    outcome: Literal['ready', 'failed', 'cancelled']
    error: str | None
