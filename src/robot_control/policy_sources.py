"""Resolve the two filesystem views of registered policy directories."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from rc_policy_sdk.catalog import policy_id


MANIFEST_NAMES = ('policy.yaml', 'policy.yaml.example', 'policy.yml', 'policy.yml.example',
                  'policy.json', 'policy.json.example')


@dataclass(frozen=True)
class PolicySource:
    source_id: str
    host_directory: Path
    client_directory: Path


def checked_directory(path):
    path = Path(path)
    if path.is_symlink() or any(parent.is_symlink() for parent in path.parents):
        raise ValueError(f'{path}: symlink policy directory is not supported')
    if not path.is_dir():
        raise ValueError(f'{path}: missing policy directory')
    return path


def configured_paths(value):
    if not isinstance(value, Mapping):
        raise ValueError('policy_sources must be an object')
    result = {}
    for name, value in value.items():
        policy_id(name)
        if not isinstance(value, str) or not Path(value).is_absolute() or '..' in Path(value).parts:
            raise ValueError(f'{name}: policy source needs an absolute directory')
        path = Path(value)
        if path.name != name:
            raise ValueError(f'{name}: source directory basename differs')
        result[name] = path
    return result


def resolve_policy_sources(default_directory, configured_sources, runtime_context):
    default = Path(default_directory).resolve()
    context = runtime_context or {}
    result = {}
    if default.is_dir():
        for folder in sorted(default.iterdir()):
            if folder.is_dir() and any((folder / name).is_file() for name in MANIFEST_NAMES):
                host = folder
                if 'client_root' in context:
                    from .runtime_spec import map_host_path
                    host = Path(map_host_path(folder, default, context))
                result[folder.name] = PolicySource(folder.name, host, folder)

    mappings = context.get('policy_sources', {})
    requested = {name: row['host_directory'] for name, row in mappings.items() if row.get('registered', True)}
    for name, path in configured_paths(configured_sources).items():
        if name in mappings and str(path) != mappings[name]['host_directory']:
            raise ValueError(f'{name}: configured policy source differs from setup mapping')
        requested[name] = str(path)

    for name, host in configured_paths(requested).items():
        if name in result:
            raise ValueError(f'{name}: duplicate built-in and registered policy source')
        if context and name not in mappings:
            raise ValueError(f'{name}: external source needs a setup mount')
        client = Path(mappings[name]['client_directory']) if name in mappings else host
        if not client.is_absolute() or client.name != name or '..' in client.parts:
            raise ValueError(f'{name}: invalid client policy source directory')
        checked_directory(client)
        result[name] = PolicySource(name, host, client)
    return result
