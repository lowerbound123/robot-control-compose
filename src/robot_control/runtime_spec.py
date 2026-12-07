"""Frozen deployment inputs and exact ownership-bearing runtime handles."""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path

LABEL = 'io.robot-control.'


def project_name(deployment, policy, run, generation):
    # Hash the original ID, so underscores never collide with hyphens.
    digest = hashlib.sha256(json.dumps([deployment, policy, run, generation]).encode()).hexdigest()[:24]
    return f'rcp-{digest}'


@dataclass(frozen=True)
class DeploymentSpec:
    policy_id: str
    directory: str
    config_version: int
    config_json: str
    model_json: str
    image_id: str
    anchor_id: str
    socket: str
    anchor_epoch: str = ""
    kind: str = 'policy'
    connector_journal: str = ''


@dataclass
class DeploymentHandle:
    deployment_id: str
    daemon_id: str
    policy_id: str
    run_id: str
    generation: int
    project: str
    anchor_id: str
    socket: str
    anchor_epoch: str = ''
    container_id: str = ''
    host_instance_id: str = ''
    phase: str = 'intent'
    uncertain: bool = False
    cleanup_forced: bool = False
    resources: list = field(default_factory=list)
    kind: str = 'policy'
    connector_journal: str = ''
    create_error: str = ''
    image_digest: str = ''
    bind_mounts: list = field(default_factory=list)

    def labels(self):
        labels = {LABEL + key: str(value) for key, value in dict(deployment=self.deployment_id,
            policy=self.policy_id, run=self.run_id, generation=self.generation, project=self.project).items()}
        if self.kind == 'connector':
            labels[LABEL + 'connector'] = labels.pop(LABEL + 'policy')
            labels[LABEL + 'kind'] = 'connector'
        return labels


@dataclass(frozen=True)
class ContainerExitProof:
    deployment_id: str
    daemon_id: str
    policy_id: str
    run_id: str
    generation: int
    container_id: str
    host_instance_id: str
    removed: bool
    forced: bool
    # Identity token is issued only by the manager and checked by the bound process.
    authority: object = field(repr=False, compare=False)


def map_host_path(value, directory, context):
    import os
    path = Path(value).expanduser()
    mappings = list(context.get('policy_sources', {}).values())
    if context.get('policy_directory'):
        mappings.append(context['policy_directory'])
    mappings.append(dict(client_directory=context['client_root'], host_directory=context['host_root']))
    mappings.sort(key=lambda row: len(Path(row['client_directory']).parts), reverse=True)
    if not path.is_absolute():
        # Project the base first so ../resources stays relative to the host source.
        base = map_host_path(str(directory), directory, context) if Path(directory).is_absolute() else str(directory)
        return os.path.normpath(Path(base) / path)
    for row in mappings:
        client = Path(row['client_directory'])
        if path.is_relative_to(client):
            return os.path.normpath(Path(row['host_directory']) / path.relative_to(client))
    return str(path)
