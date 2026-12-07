"""Resolve user-selected MaaS configuration files."""
from pathlib import Path


def resolve_config_path(path, project_root):
    if not isinstance(path, (str, Path)) or not str(path).strip():
        raise ValueError('model config path must be nonempty')
    result = Path(path).expanduser()
    return (result if result.is_absolute() else Path(project_root) / result).resolve()
