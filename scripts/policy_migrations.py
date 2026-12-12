"""Prepare policy-owned configuration changes via a finite JSON exchange."""
from __future__ import annotations

from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import subprocess
import uuid

from rc_policy_sdk.migrations import MigrationInput


def digest(path):
    if path.is_symlink():
        raise ValueError(f'{path}: symlink configuration is not supported')
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def config_document_path(relative):
    """Business configuration may never designate release, code or deployment controls."""
    path = Path(relative)
    if path.is_absolute() or '..' in path.parts or not path.parts:
        return False
    reserved_dirs = {'src', 'vendor', 'tests', 'dependencies', 'release', 'releases', 'state',
                     'docker', 'scripts', 'schemas', 'licenses', 'node_modules', 'kernels'}
    if any(part.startswith('.') or part.casefold() in reserved_dirs for part in path.parts):
        return False
    name = path.name.casefold()
    if name.startswith(('compose.', 'docker-compose.', 'dockerfile.', 'source_manifest.')):
        return False
    if name in ('bundle.json', 'manifest.json', 'image-catalog.json', 'config-state.json',
                'release-state.json', 'package.json', 'package-lock.json', 'provenance.json'):
        return False
    return (path.suffix.casefold() in ('.json', '.yaml', '.yml') and
            not name.endswith(('.schema.json', '_manifest.json', '-manifest.json')))


def managed_files(directory):
    """Templates explicitly designate writable configuration. Keep code and vendor files out."""
    yield directory / 'policy.yaml'
    for template in sorted(directory.rglob('*.example')):
        file = template.with_suffix('')
        if file.name != 'policy.yaml' and config_document_path(file.relative_to(directory)):
            yield file
    for name in ('model.json', 'provider.yaml'):
        if (directory / name).exists():
            yield directory / name
    for file in sorted((directory / 'providers').glob('*.yaml')):
        if config_document_path(file.relative_to(directory)):
            yield file


def run_image(directory, spec, request, image):
    """No policy imports or writable host mounts. Always reclaim a timed-out migration."""
    container = 'rc-config-migration-' + uuid.uuid4().hex
    command = ['docker', 'run', '--rm', '-i', '--name', container, '--pull', 'never', '--network', 'none',
               '--read-only', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
               '--entrypoint', 'python', image, '-m', 'rc_policy_sdk.migrations',
               '--directory', spec.image_policy_root, '--entry', spec.migration_entry]
    try:
        result = subprocess.run(command, input=json.dumps(asdict(request), allow_nan=False), capture_output=True,
                                text=True, check=True, timeout=30)
    except subprocess.TimeoutExpired:
        subprocess.run(['docker','rm','-f',container], capture_output=True, timeout=10)
        raise ValueError(f'{directory.name}: policy migration timed out') from None
    except subprocess.CalledProcessError:
        raise ValueError(f'{directory.name}: policy migration failed; check the prepared policy image') from None
    return json.loads(result.stdout)


def prepare_migration(directory, *, runner, image, bundle_directory=None):
    from robot_control.image_catalog import runtime_bundle
    from config_files import read_json
    from robot_control.yaml_config import load_yaml_config
    from robot_control.policy_catalog import load_policy_config
    from robot_control.policy_sources import checked_directory
    checked_directory(directory)
    marker = directory / 'config-state.json'
    expected = {}
    bundle_directory = bundle_directory or directory
    spec = runtime_bundle(bundle_directory) if (bundle_directory / 'bundle.json').exists() else None
    if not spec or not spec.migration_entry:
        return {}, set(), {}, []
    wanted = spec.config_schema_version
    marker_hash = digest(marker)
    previous = read_json(marker) if marker_hash else None
    if previous is not None and (previous.get('source_id') != directory.name or type(previous.get('config_schema_version')) is not int):
        raise ValueError(f'{directory.name}: invalid config-state.json')
    version = previous['config_schema_version'] if previous else 0
    if version > wanted:
        raise ValueError(f'{directory.name}: incompatible configuration schema version {version}')
    paths = set(managed_files(directory))
    paths.update(directory / path.relative_to(bundle_directory) for path in managed_files(bundle_directory))
    docs, templates = {}, {}
    for path in sorted(paths):
        if not path.parent.resolve().is_relative_to(directory) or path.is_symlink():
            raise ValueError(f'{path}: escaping or symlink configuration input')
        name = path.relative_to(directory).as_posix()
        read = read_json if path.suffix == '.json' else load_yaml_config
        if name == 'policy.yaml':
            read = load_policy_config
        expected[name] = digest(path)
        if expected[name] is not None:
            docs[name] = read(path)
        template = bundle_directory / (name + '.example')
        if template.is_file():
            templates[name] = read(template)
    if version == wanted:
        retired = previous.get('removed_paths', []) if previous else []
        if not isinstance(retired, list) or any(not isinstance(name, str) or not config_document_path(name)
                or name == 'policy.yaml' for name in retired):
            raise ValueError(f'{directory.name}: invalid removed configuration paths')
        if any((directory / name).exists() for name in retired):
            raise ValueError(f'{directory.name}: a retired configuration file reappeared')
        # Policy has approved this schema; defaults already migrated. Missing private
        # documents are still initialized from their templates by setup.
        policy_stamps = {directory / 'policy.yaml': expected['policy.yaml']} if 'policy.yaml' in expected else {}
        return {directory / k:v for k,v in docs.items()}, {directory / k for k in retired}, policy_stamps, []
    request = MigrationInput(version, wanted, docs, expected, templates)
    if docs:
        if runner is None:
            if image is None:
                raise ValueError(f'{directory.name}: configuration migration requires the prepared policy environment; run setup')
            result = run_image(directory, spec, request, image(directory))
        else:
            result = runner(directory, spec, request)
    else:
        result = dict(config_schema_version=wanted, documents={}, removed_paths=[])
    if not isinstance(result, dict):
        raise ValueError(f'{directory.name}: migration result must be an object')
    if type(result.get('config_schema_version')) is not int or result['config_schema_version'] != wanted:
        raise ValueError(f'{directory.name}: invalid resulting config schema version')
    values, removed = result.get('documents'), result.get('removed_paths')
    if (not isinstance(values, dict) or not isinstance(removed, (tuple, list))
            or not all(isinstance(v, dict) for v in values.values()) or not set(values).issubset(expected)
            or not all(isinstance(name, str) for name in removed)
            or not set(removed).issubset(expected) or set(values).intersection(removed) or 'policy.yaml' in removed):
        raise ValueError(f'{directory.name}: migration attempted an invalid configuration change')
    stamps = {directory / name: stamp for name, stamp in expected.items()}
    stamps[marker] = marker_hash
    state = dict(source_id=directory.name, config_schema_version=wanted, removed_paths=sorted(removed))
    marker_changes = [(marker, (json.dumps(state) + '\n').encode())]
    return {directory / k:v for k,v in values.items()}, {directory / k for k in removed}, stamps, marker_changes
