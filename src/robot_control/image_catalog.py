"""Resolve metadata-only entries generated with a release's immutable image inventory."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re


def catalog_component(directory, kind):
    directory = Path(directory).absolute()
    if directory.parent.name != kind:
        return None
    index = directory.parent.parent / 'release/image-catalog.json'
    if not index.exists() and not index.is_symlink():
        return None
    if index.is_symlink() or index.parent.is_symlink() or directory.is_symlink():
        raise ValueError(f'{directory}: symlink image catalog')
    name = f'{kind}/{directory.name}'
    raw = index.read_bytes()
    catalog = json.loads(raw)
    if (not isinstance(catalog, dict) or type(catalog.get('catalog_version')) is not int or
            catalog['catalog_version'] != 1 or not isinstance(catalog.get('components'), dict)):
        raise ValueError(f'{index}: unsupported catalog version')
    row = catalog['components'].get(name)
    if row is None:
        return None
    expected = {'bundle.json', 'compose.yaml'} if kind == 'policy' else {'compose.yaml'}
    if (not isinstance(row, dict) or not re.fullmatch(r'sha256:[a-f0-9]{64}', str(row.get('image_digest')))
            or not isinstance(row.get('files'), dict) or set(row['files']) != expected):
        raise ValueError(f'{name}: incomplete image catalog')
    release = os.environ.get('RC_RELEASE_MANIFEST')
    if release:
        manifest = json.loads(Path(release).read_text())
        digest = hashlib.sha256(raw).hexdigest()
        components = {part['name']: part for part in manifest['components']}
        if (manifest['artifacts'].get('deployment/release/image-catalog.json') != digest or
                components.get(name, {}).get('image_digest') != row['image_digest']):
            raise ValueError(f'{name}: image catalog differs from active release')
    for file, checksum in row['files'].items():
        path = directory / file
        if path.is_symlink() or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != checksum:
            raise ValueError(f'{path}: image catalog checksum mismatch')
    return row


def validate_source_entry(directory, kind):
    directory = Path(directory)
    if catalog_component(directory, kind) is None and not (directory / 'main.py').is_file():
        raise ValueError(f'{kind} {directory.name}: missing main.py')


def runtime_bundle(directory):
    from rc_policy_sdk.bundle import load_bundle, read_bundle_metadata
    if catalog_component(directory, 'policy') is not None:
        return read_bundle_metadata(directory)
    return load_bundle(directory)
