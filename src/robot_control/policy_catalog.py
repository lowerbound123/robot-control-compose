"""RC/setup policy discovery; never import a policy's implementation."""
import hashlib
from pathlib import Path

from rc_policy_sdk.catalog import (migrate_connector_switch_settings, policy_id, socket_path,
                                   RetiredSwitchSetting, validate_policy)
from .config_paths import policy_config_path
from .policy_sources import MANIFEST_NAMES, resolve_policy_sources
from .yaml_config import load_yaml_config


def load_policy_config(path, *, raw=None):
    return migrate_connector_switch_settings(load_yaml_config(path, raw=raw))


def read_descriptor(directory):
    directory = Path(directory)
    if directory.is_symlink():
        raise ValueError('symlink policy directories are not supported')
    directory = directory.resolve()
    identity = policy_id(directory.name)
    path = policy_config_path(directory)
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ValueError(f'{identity}: missing or unreadable policy.yaml') from exc
    config = load_policy_config(path, raw=raw)
    try:
        validate_policy(config, identity)
    except RetiredSwitchSetting:
        raise
    except (ValueError, TypeError, KeyError):
        raise ValueError(f'{path}: invalid policy schema') from None
    config['id'] = identity
    if config.get('kind') != 'chain':
        from .image_catalog import validate_source_entry
        validate_source_entry(directory, 'policy')
        if not (directory / 'compose.yaml').is_file():
            raise ValueError(f'{identity}: missing compose.yaml')
    return dict(id=identity, directory=str(directory), config=config,
                digest=hashlib.sha256(raw).hexdigest(), socket=socket_path(identity))


def catalog_snapshot(root, *, sources=None, identity=None, check_member=None):
    """Read each manifest (including a failed read) at most once per query."""
    root = Path(root)
    rows = []
    if sources is None:
        sources = resolve_policy_sources(root, {}, {})
    descriptors = {}
    failures = {}

    def descriptor(name):
        if name in failures:
            raise ValueError(failures[name])
        if name not in descriptors:
            try:
                descriptors[name] = read_descriptor(sources[name].client_directory)
            except (ValueError, OSError, TypeError) as exc:
                failures[name] = str(exc)
                raise
        return descriptors[name]

    for name, source in sources.items():
        if identity is not None and name != identity:
            continue
        folder = source.client_directory
        if not folder.is_dir() or not any((folder / manifest).is_file() for manifest in MANIFEST_NAMES):
            continue
        row = dict(id=folder.name, directory=str(folder), valid=False)
        try:
            policy_id(folder.name)
            path = policy_config_path(folder)
            if not path.is_file():
                row.update(state='needs_config', error='policy.yaml has not been configured')
            else:
                config = descriptor(name)['config']
                if config.get('kind') == 'chain':
                    from .chain_config import chain_instance_ids
                    chain_instance_ids(config['policies'])
                    for member in dict.fromkeys(config['policies']):
                        if member not in sources:
                            raise ValueError(f"{member}: unknown chain member")
                        if identity is not None and check_member is not None:
                            check_member(member)
                        child = descriptor(member)
                        if child['config'].get('kind') == 'chain':
                            raise ValueError('nested native chains are not supported')
                row.update(valid=True, state='discovered', kind=config.get('kind', 'python'),
                           control_mode=config.get('execution', {}).get('control_mode'))
        except (ValueError, OSError, TypeError) as exc:
            row.update(state='invalid', error=str(exc))
        rows.append(row)
    return rows, descriptors


def discover(root, *, sources=None):
    return catalog_snapshot(root, sources=sources)[0]
