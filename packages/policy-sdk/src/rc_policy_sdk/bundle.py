"""Read a v2 policy bundle without importing the policy or model dependencies."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path, PurePosixPath
import re

from .catalog import policy_id


@dataclass(frozen=True)
class BundleSpec:
    bundle_version: int
    source_id: str
    policy_version: str
    sdk_requirement: str
    required_capabilities: tuple[str, ...]
    entry_class: str
    policy_api_version: int
    entry_file: str
    image_policy_root: str
    config_schema_version: int
    migration_entry: str | None
    contract_entry: str
    assets: tuple[dict, ...]


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f'duplicate bundle field: {key}')
        result[key] = value
    return result


def load_bundle(path: Path) -> BundleSpec:
    spec = read_bundle_metadata(path)
    path = Path(path)
    validate_bundle(spec, directory=path if path.is_dir() else path.parent)
    return spec


def read_bundle_metadata(path: Path) -> BundleSpec:
    """Read the manifest only, e.g. from a digest-verified image catalog."""
    file = Path(path)
    if file.is_dir():
        file = file / 'bundle.json'
    if file.is_symlink():
        raise ValueError(f'symlink bundle: {file}')
    value = json.loads(file.read_text(encoding='utf-8'), object_pairs_hook=_object)
    if not isinstance(value, dict):
        raise ValueError(f'{file}: expected an object')
    for key in ('required_capabilities', 'assets'):
        if not isinstance(value.get(key), list):
            raise ValueError(f'{file}: {key} must be an array')
        value[key] = tuple(value[key])
    try:
        spec = BundleSpec(**value)
    except TypeError as exc:
        raise ValueError(f'{file}: {exc}') from exc
    _validate_metadata(spec, directory=file.parent)
    return spec


def _validate_metadata(spec: BundleSpec, *, directory: Path) -> None:
    directory = Path(directory)
    if type(spec.bundle_version) is not int or spec.bundle_version != 2:
        raise ValueError(f'unsupported bundle_version {spec.bundle_version!r}')
    if policy_id(spec.source_id) != directory.name:
        raise ValueError(f'bundle source_id must match {directory.name}')
    for name in ('policy_version', 'sdk_requirement'):
        if not isinstance(getattr(spec, name), str) or not getattr(spec, name).strip():
            raise ValueError(f'expected {name}')
    if type(spec.config_schema_version) is not int or spec.config_schema_version < 0:
        raise ValueError('invalid config_schema_version')
    if spec.migration_entry is not None and (
        not isinstance(spec.migration_entry, str) or
        not re.fullmatch(r'[a-zA-Z_]\w*(?:\.[a-zA-Z_]\w*)*:[a-zA-Z_]\w*', spec.migration_entry)
    ):
        raise ValueError('invalid migration_entry')
    if not isinstance(spec.image_policy_root, str):
        raise ValueError('invalid image_policy_root')
    root = PurePosixPath(spec.image_policy_root)
    if not root.is_absolute() or '..' in root.parts or str(root) == '/':
        raise ValueError('invalid image_policy_root')
    if spec.entry_class != 'Policy' or type(spec.policy_api_version) is not int or spec.policy_api_version != 2:
        raise ValueError('bundle requires entry_class Policy and policy_api_version 2')
    if spec.entry_file != 'main.py' or spec.contract_entry != 'tests/contract_case.py:build_case':
        raise ValueError('invalid v2 policy or contract entry')
    if (any(not isinstance(item, str) or not re.fullmatch(r'[A-Za-z0-9_]+', item)
            for item in spec.required_capabilities) or
            len(set(spec.required_capabilities)) != len(spec.required_capabilities)):
        raise ValueError('invalid required_capabilities')
    for asset in spec.assets:
        if not isinstance(asset, dict) or not all(isinstance(asset.get(key), str) and asset[key]
                                                   for key in ('kind', 'description')):
            raise ValueError('asset requires kind and description')

def validate_bundle(spec: BundleSpec, *, directory: Path) -> None:
    directory = Path(directory)
    _validate_metadata(spec, directory=directory)
    for name in (spec.entry_file, spec.contract_entry.split(':')[0]):
        path = directory / name
        if not path.is_file() or not path.resolve().is_relative_to(directory.resolve()):
            raise ValueError(f'missing or escaping entry: {name}')
