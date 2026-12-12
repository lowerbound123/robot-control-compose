"""Verify immutable, content-addressed scene packs prepared outside the controller."""

from hashlib import sha256
import json
from pathlib import Path
import re


def signature(data):
    return sha256(json.dumps(data, sort_keys=True, allow_nan=False).encode()).hexdigest()


def hashes(folder):
    return {
        str(path.relative_to(folder)): sha256(path.read_bytes()).hexdigest()
        for path in sorted(folder.rglob("*"))
        if path.is_file() and path != folder / "manifest.json"
    }


def selected(source, digest=None):
    source = Path(source)
    cache = source / ".cache"
    digest = digest or (cache / "ACTIVE").read_text().strip()
    if not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("invalid scene digest")
    folder = cache / digest
    if cache.is_symlink() or folder.is_symlink() or any(p.is_symlink() for p in folder.rglob("*")):
        raise ValueError("scene pack must not contain symlinks")
    spec = json.loads((folder / "manifest.json").read_text())
    if (
        spec["engine"] != source.name
        or spec["files"] != hashes(folder)
        or not spec["files"]
        or signature(spec) != digest
    ):
        raise ValueError("scene integrity check failed")
    return folder, dict(spec, digest=digest)
