"""Select a policy's image baseline and its explicit Compose overrides."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal


@dataclass(frozen=True)
class DeploymentProfile:
    mode: Literal['source', 'image']
    compose_files: tuple[Path, ...]
    policy_root: str
    development: bool = False

    @classmethod
    def for_source(cls, directory, development=False):
        directory = Path(directory)
        files = [directory / 'compose.yaml']
        if development:
            overlay = directory / 'compose.dev.yaml'
            if not overlay.is_file():
                raise ValueError(f'{directory.name}: missing requested compose.dev.yaml')
            files.append(overlay)
        if (directory / 'bundle.json').is_file():
            from .image_catalog import runtime_bundle
            bundle = runtime_bundle(directory)
            return cls('image', tuple(files), bundle.image_policy_root, development)
        return cls('source', tuple(files), f'/workspace/policy/{directory.name}', development)


def release_image(source, declared, *, kind='policy'):
    path = os.environ.get('RC_RELEASE_MANIFEST')
    if path:
        manifest = json.loads(Path(path).read_text())
        for component in manifest['components']:
            if component['name'] == f'{kind}/{source}':
                digest = component.get('image_digest')
                if not isinstance(digest, str) or not digest.startswith('sha256:'):
                    raise ValueError(f'{kind}/{source}: release lacks image identity')
                return digest
    return declared


def validate_host_bundle(directory, info):
    if not (directory / 'bundle.json').is_file():
        return
    from packaging.specifiers import SpecifierSet
    from packaging.version import Version
    from .image_catalog import runtime_bundle
    bundle = runtime_bundle(directory)
    installed = info.get('sdk_version')
    if not installed or Version(installed) not in SpecifierSet(bundle.sdk_requirement):
        raise RuntimeError(f'{bundle.source_id}: SDK {installed} does not satisfy {bundle.sdk_requirement}')
    missing = [cap for cap in bundle.required_capabilities if info.get(cap) is not True]
    if missing:
        raise RuntimeError(f'{bundle.source_id}: policy host lacks capabilities {", ".join(missing)}')
