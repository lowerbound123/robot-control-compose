"""Validated manifests, exact dotted edits, and session-local configuration."""
from __future__ import annotations

import copy
import json
import math
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any


def atomic_json(path: Path, value: Any) -> None:
    data = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def dotted_get(config: dict, path: str) -> Any:
    value: Any = config
    for part in path.split("."):
        if not part or not isinstance(value, dict) or part not in value:
            raise ValueError(f"未知配置字段：{path}")
        value = value[part]
    return value


def dotted_set(config: dict, path: str, value: Any) -> None:
    dotted_get(config, path)
    parts = path.split(".")
    parent = config
    for part in parts[:-1]:
        parent = parent[part]
    parent[parts[-1]] = value


from rc_policy_sdk.catalog import validate_policy
from .policy_catalog import read_descriptor, catalog_snapshot, load_policy_config
from .policy_sources import PolicySource, checked_directory, configured_paths, resolve_policy_sources
from .config_paths import rc_config_path, policy_config_path
from .yaml_config import load_yaml_config, save_yaml_config


def changed_config(config: dict, path: str, value: Any) -> tuple[dict, bool]:
    if path == "id" or path.startswith("id."):
        raise ValueError("policy id 不允许重命名；请创建另一 policy 目录")
    result = copy.deepcopy(config)
    dotted_set(result, path, value)
    validate_policy(result)
    return result, path in config.get("hot_reloadable", [])


def load_rc(path: Path) -> dict:
    path = rc_config_path(path)
    config = load_yaml_config(path)
    from .connector_config import validate_connectors
    validate_connectors(config)
    try:
        return _validate_rc(config)
    except (ValueError, TypeError, KeyError):
        raise ValueError(f'{path}: invalid RC schema') from None


def _validate_rc(config):
    if config.get("schema_version") != 3:
        raise ValueError("RC schema_version 必须为 3")
    if {'policy_hosts', 'conda_executable'} & config.keys():
        raise ValueError('legacy policy_hosts/conda_executable fields are not supported')
    hz = config.get("frequency_hz", 30)
    if isinstance(hz, bool) or not isinstance(hz, (int, float)) or not math.isfinite(hz) or hz <= 0:
        raise ValueError("frequency_hz 必须为有限正数")
    from .connector_config import validate_connectors
    validate_connectors(config)
    from .safety import ModeLimiter
    from .safety_config import safety_settings
    from .direct import control_settings
    from .mcp_config import mcp_settings
    from .tui_config import tui_settings
    from .log_format import logging_settings
    config['safety'] = safety_settings(config.get('safety', {}))
    ModeLimiter(config["safety"], hz)
    config["direct_control"] = control_settings(config.get("direct_control"))
    config["mcp"] = mcp_settings(config.get("mcp"))
    config["tui"] = tui_settings(config.get("tui"))
    config['logging'] = logging_settings(config.get('logging', {}))
    from .global_state_config import settings as global_settings
    config['global_state'] = global_settings(config.get('global_state'))
    for key in ("initialize_s", "inference_s", "release_s", "shutdown_s"):
        timeout = config.get("timeouts", {}).get(key, {"initialize_s": 600, "inference_s": 60, "release_s": 30, "shutdown_s": 115}[key])
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError(f"timeouts.{key} 必须为有限正数")
    for key in ("policy_directory", "outputs_directory"):
        if not isinstance(config.get(key), str) or not config[key]:
            raise ValueError(f"RC 必须指定 {key}")
    configured_paths(config.get("policy_sources", {}))
    return config


@dataclass
class PolicyRecord:
    directory: Path
    config: dict
    version: int = 1
    members: tuple = ()
    instance_id: str | None = None

    def __post_init__(self):
        if self.instance_id is None:
            self.instance_id = self.config['id']

    @property
    def source_id(self):
        return self.config['id']

    @property
    def runtime_config(self):
        return {**copy.deepcopy(self.config), 'id': self.instance_id}

    @property
    def is_chain(self):
        return self.config.get("kind") == "chain"

    @property
    def scheduling_member(self):
        return self.members[0] if self.is_chain else self

    @property
    def execution(self):
        return self.scheduling_member.config["execution"]


def validate_entry(directory: Path) -> None:
    # Source belongs to the host interpreter, which may be newer than RC.
    from .image_catalog import validate_source_entry
    validate_source_entry(directory, 'policy')


class PolicyRegistry:
    def __init__(self, directory: Path, *, sources=None):
        self.directory = directory.resolve()
        self._sources = dict(sources or {})
        self.external_sources = {name: source for name, source in (sources or {}).items()
                                 if source.client_directory.parent != self.directory}
        self._records: dict[str, PolicyRecord] = {}
        self._directory_identities = {}

    def source(self, identity):
        from rc_policy_sdk.catalog import policy_id
        policy_id(identity)
        if identity in self.external_sources:
            if (self.directory / identity).exists():
                raise ValueError(f'{identity}: duplicate built-in and registered policy source')
            source = self.external_sources[identity]
            checked_directory(source.client_directory)
        else:
            folder = self.directory / identity
            checked_directory(folder)
            source = self._sources.get(identity, PolicySource(identity, folder, folder))
        status = source.client_directory.stat()
        key = (status.st_dev, status.st_ino)
        if key != self._directory_identities.setdefault(identity, key):
            raise ValueError(f'{identity}: policy source directory was replaced; restart to register it again')
        return source

    def catalog_snapshot(self, identity=None):
        sources = resolve_policy_sources(self.directory, {}, {})
        for name in self.external_sources:
            sources[name] = self.source(name)
        return catalog_snapshot(self.directory, sources=sources, identity=identity, check_member=self.source)

    def list(self) -> list[dict]:
        return self.catalog_snapshot()[0]

    def cached_record(self, identity):
        """Return an installed record without loading or resolving any source."""
        return self._records.get(identity)

    def get(self, identity: str, *, refresh=False) -> PolicyRecord:
        if refresh:
            self.refresh(identity)
        record = self._get_raw(identity)
        if record.is_chain and not record.members:
            record = self.resolve_chain(record)
            self._records[identity] = record
        return record

    def snapshot(self, identity):
        from rc_policy_sdk.catalog import policy_id
        policy_id(identity)
        descriptor = read_descriptor(self.source(identity).client_directory)
        old = self._records.get(identity)
        record = PolicyRecord(Path(descriptor['directory']), descriptor['config'], old.version + 1 if old else 1)
        if record.is_chain:
            children = {}
            for name in dict.fromkeys(record.config['policies']):
                item = read_descriptor(self.source(name).client_directory)
                previous = self._records.get(name)
                children[name] = PolicyRecord(Path(item['directory']), item['config'], previous.version+1 if previous else 1)
            if any(child.is_chain for child in children.values()):
                raise ValueError('nested native chains are not supported')
            record = self.resolve_chain(record, sources=children)
        return record

    def install(self, record):
        self._records[record.config['id']] = record

    def refresh(self, identity=None):
        from rc_policy_sdk.catalog import policy_id
        identities = [identity] if identity is not None else [row['id'] for row in self.list() if row['valid']]
        for name in identities:
            policy_id(name)
            self.install(self.snapshot(name))

    def _get_raw(self, identity: str) -> PolicyRecord:
        if identity not in self._records:
            self.refresh(identity)
        return self._records[identity]

    def resolve_chain(self, record, overrides=None, *, sources=None):
        from .chain_config import chain_commands, chain_instance_ids
        validate_policy(record.config)
        members = []
        retained = {child.instance_id: child for child in record.members}
        for source, identity in zip(record.config['policies'], chain_instance_ids(record.config['policies'])):
            child = (overrides or {}).get(identity) or retained.get(identity)
            if child is None:
                child = (sources or {}).get(source) or self._get_raw(source)
            if child.is_chain:
                raise ValueError(f"{source}: native chain cannot be a chain member")
            validate_policy(child.config, source)
            validate_entry(child.directory)
            child = PolicyRecord(child.directory, copy.deepcopy(child.config), child.version, instance_id=identity)
            if members and child.execution['control_mode'] != members[0].execution['control_mode']:
                raise ValueError(f"{identity}: control_mode differs from chain head")
            members.append(child)
        chain_commands(members)
        return PolicyRecord(record.directory, copy.deepcopy(record.config), record.version, tuple(members))

    @staticmethod
    def resolve_member(record, identity):
        for member in record.members:
            if member.instance_id == identity:
                return member
        matches = [member for member in record.members if member.source_id == identity]
        if len(matches) > 1:
            raise ValueError(f"ambiguous policy {identity}; choose " + ', '.join(m.instance_id for m in matches))
        if matches:
            return matches[0]
        raise ValueError(f'{identity}: not_running')

    def save_record(self, record):
        source = record.source_id
        if record.directory != self.source(source).client_directory:
            raise ValueError('policy source directory differs')
        config = copy.deepcopy(record.config)
        validate_policy(config, source)
        path = policy_config_path(record.directory)
        # Verify disk ownership before replacing a source manifest.
        validate_policy(load_policy_config(path), source)
        save_yaml_config(path, config)
        previous = self._records.get(source)
        self._records[source] = PolicyRecord(record.directory, config, max(previous.version if previous else 1, record.version))
        return path

    def propose_chain(self, identities, overrides=None):
        config = {"schema_version": 3, "id": "default_chain", "kind": "chain", "policies": list(identities)}
        existing = self._records.get("default_chain")
        if existing is not None and not existing.is_chain:
            raise ValueError("default_chain is occupied by an ordinary policy")
        folder = self.directory / "default_chain"
        # Check disk ownership even with a cached record; neither a renamed ID
        # nor a replaced destination may overwrite another policy's manifest.
        if ((existing is not None and existing.directory != folder)
                or any(row['id'] == 'default_chain' and Path(row['directory']) != folder for row in self.list())):
            raise ValueError("default_chain must be the native chain in policy/default_chain")
        path = policy_config_path(folder)
        if path.exists():
            on_disk = load_yaml_config(path)
            validate_policy(on_disk, folder.name)
            if on_disk.get('kind') != 'chain' or on_disk.get('id', folder.name) != 'default_chain':
                raise ValueError('policy/default_chain is occupied by another policy')
            if existing is None:
                existing = self._get_raw('default_chain')
        record = PolicyRecord(folder, config, existing.version + 1 if existing else 1)
        sources = {source: self.snapshot(source) for source in dict.fromkeys(record.config["policies"])}
        return self.resolve_chain(record, overrides, sources=sources)

    def save_chain(self, identities, *, guard=None):
        record = self.propose_chain(identities)
        path = policy_config_path(record.directory)
        save_yaml_config(path, record.config, guard=guard)
        return path

    def commit(self, identity: str, config: dict) -> PolicyRecord:
        validate_policy(config)
        record = self._get_raw(identity)
        if config["id"] != identity:
            raise ValueError("不能修改 policy 身份")
        record = PolicyRecord(record.directory, copy.deepcopy(config), record.version + 1, record.members)
        self._records[identity] = record
        return record

    def save(self, identity: str) -> Path:
        return self.save_record(self.get(identity))
