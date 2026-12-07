"""RC/setup policy discovery; never import a policy's implementation."""
import hashlib
from pathlib import Path

from rc_policy_sdk.catalog import (migrate_connector_switch_settings, policy_id, socket_path,
                                   validate_connector_switch_settings, validate_policy)
from .config_paths import policy_config_path
from .yaml_config import load_yaml_config


def load_policy_config(path):
    return migrate_connector_switch_settings(load_yaml_config(path))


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
    config = load_policy_config(path)
    validate_connector_switch_settings(config)
    try:
        validate_policy(config, identity)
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


def discover(root, *, sources=None):
    root = Path(root)
    rows = []
    if sources is None:
        from .policy_sources import resolve_policy_sources
        sources = resolve_policy_sources(root, {}, {})
    for source in sources.values():
        folder = source.client_directory
        if not folder.is_dir() or not any((folder / name).is_file() for name in ('policy.yaml', 'policy.yaml.example', 'policy.yml', 'policy.yml.example', 'policy.json', 'policy.json.example')):
            continue
        row = dict(id=folder.name, directory=str(folder), valid=False)
        try:
            policy_id(folder.name)
            path = policy_config_path(folder)
            if not path.is_file():
                row.update(state='needs_config', error='policy.yaml has not been configured')
            else:
                descriptor = read_descriptor(folder)
                config = descriptor['config']
                if config.get('kind') == 'chain':
                    from .chain_config import chain_instance_ids
                    chain_instance_ids(config['policies'])
                    for member in dict.fromkeys(config['policies']):
                        if member not in sources:
                            raise ValueError(f"{member}: unknown chain member")
                        child = read_descriptor(sources[member].client_directory)
                        if child['config'].get('kind') == 'chain':
                            raise ValueError('nested native chains are not supported')
                row.update(valid=True, state='discovered', kind=config.get('kind', 'python'),
                           control_mode=config.get('execution', {}).get('control_mode'))
        except (ValueError, OSError, TypeError) as exc:
            row.update(state='invalid', error=str(exc))
        rows.append(row)
    return rows
