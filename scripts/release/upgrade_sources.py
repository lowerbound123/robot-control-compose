"""Read-only candidate compatibility and opt-in policy configuration migration."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess

from packaging.specifiers import SpecifierSet
from rc_policy_sdk.bundle import load_bundle
from rc_policy_sdk.catalog import migrate_connector_switch_settings, validate_policy
from robot_control.release_state import active_state, checked, read_json, safe_name, sha256
from robot_control.yaml_config import load_yaml_config, render_yaml_config
from policy_migrations import prepare_migration
from policy_setup import host_sources, policy_build_environment


def _assets(folder, live, root, context, development):
    # Resolve the Compose the runtime will actually consume against the canonical
    # source's host directory and private deployment.env. Never echo its environment.
    env = {key: os.environ[key] for key in ('PATH','HOME','LANG','DOCKER_CONTEXT','DOCKER_HOST') if key in os.environ}
    policy_build_environment(root, live, env)
    env.update(RC_HOST_PROJECT_ROOT=str(root), RC_UID=str(context['uid']), RC_GID=str(context['gid']))
    args = ['docker','compose','--project-directory',str(live),'--env-file',
            str(live / 'deployment.env') if (live / 'deployment.env').is_file() else '/dev/null',
            '-f', str(folder / 'compose.yaml')]
    if development:
        args.extend(['-f', str(checked(live / 'compose.dev.yaml'))])
    config = subprocess.run([*args,'config','--format','json'], env=env, capture_output=True, text=True, timeout=20)
    if config.returncode:
        raise ValueError(f'{live.name}: policy Compose or its declared resources cannot be resolved')
    services = json.loads(config.stdout)['services']
    if set(services) != {'policy'}:
        raise ValueError(f'{live.name}: expected one policy service')
    mounts = []
    for mount in services['policy'].get('volumes', []):
        if mount['type'] != 'bind':
            continue
        if not Path(mount['source']).exists():
            raise ValueError(f"{live.name}: missing bind for {mount['target']}")
        mounts.append({'source': mount['source'], 'target': mount['target'], 'read_only': bool(mount.get('read_only'))})
    return mounts


def _compatible(spec, sdk_version, capabilities):
    if sdk_version not in SpecifierSet(spec.sdk_requirement):
        raise ValueError(f'{spec.source_id}: candidate SDK {sdk_version} does not meet {spec.sdk_requirement}')
    missing = set(spec.required_capabilities) - capabilities
    if missing:
        raise ValueError(f'{spec.source_id}: missing candidate capabilities {", ".join(sorted(missing))}')


def _add(documents, path, before, after):
    path = checked(path)
    if path in documents:
        raise ValueError(f'conflicting source configuration writes: {path}')
    if sha256(path) != before:
        raise ValueError(f'{path}: configuration changed during preflight')
    if (path.read_bytes() if before is not None else None) != after:
        documents[path] = before, after


def _migration(documents, directory, bundle, image_id, switch_update):
    if not image_id:
        raise ValueError(f'{directory.name}: migration requires an immutable candidate policy image')
    values, removed, stamps, markers = prepare_migration(directory, runner=None,
        image=lambda _: image_id, bundle_directory=bundle)
    policy_path = directory / 'policy.yaml'
    if switch_update:
        before, migrated = switch_update
        if stamps.get(policy_path) != before:
            raise ValueError(f'{policy_path}: configuration changed during preflight')
        if policy_path not in values:
            _add(documents, policy_path, before, render_yaml_config(policy_path, migrated))
    for path, value in values.items():
        if path not in stamps:
            continue
        if path.name == 'policy.yaml':
            validate_policy(value, directory.name)
        template = bundle / (path.relative_to(directory).as_posix() + '.example')
        data = ((json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2)+'\n').encode()
                if path.suffix == '.json' else render_yaml_config(path, value, template=template if template.is_file() else None))
        _add(documents, path, stamps[path], data)
    for path in removed:
        if path in stamps:
            _add(documents, path, stamps[path], None)
    for path, data in markers:
        _add(documents, path, stamps[path], data)
    # An unchanged model/provider document can still be an input to a changed
    # output. The upgrade journal must recheck that read dependency too.
    for path, before in stamps.items():
        if path not in documents:
            if sha256(path) != before:
                raise ValueError(f'{path}: migration input changed')
            documents[path] = before, path.read_bytes() if before is not None else None


CATALOG = Path('release/image-catalog.json')


def _catalog_updates(documents, root, candidate_dir, manifest):
    key = (Path('deployment') / CATALOG).as_posix()
    marker = checked(root / CATALOG)
    active = active_state(root / 'state')
    previous = read_json(checked(root / 'releases' / safe_name(active['release_id']) / 'manifest.json')) if active else None
    if not marker.exists():
        if previous and key in previous['artifacts']:
            raise ValueError('managed image catalog was removed')
        return set()  # Full source deployment; keep its private and development files.
    previous = previous or manifest
    expected = previous['artifacts'].get(key)
    if not expected or sha256(marker) != expected:
        raise ValueError('live image catalog does not match the installed release')
    candidate_file = checked(candidate_dir / key)
    if sha256(candidate_file) != manifest['artifacts'].get(key) or not candidate_file.exists():
        raise ValueError('candidate is missing its verified image catalog')
    old, new = read_json(marker), read_json(candidate_file)
    if old.get('catalog_version') != 1 or new.get('catalog_version') != 1:
        raise ValueError('unsupported image catalog')
    if set(old['components']) != set(new['components']):
        raise ValueError('image catalog membership changed; install the new component layout before upgrade')
    for component, row in new['components'].items():
        parts = Path(component).parts
        if len(parts) != 2 or parts[0] not in ('policy', 'connector'):
            raise ValueError(f'invalid catalog component: {component}')
        safe_name(parts[1])
        old_files, new_files = old['components'][component]['files'], row['files']
        for name in set(old_files) | set(new_files):
            if name not in ('bundle.json', 'compose.yaml'):
                raise ValueError(f'unmanaged file in image catalog: {component}/{name}')
            artifact = f'deployment/{component}/{name}'
            target = checked(root / component / name)
            if old_files.get(name) != previous['artifacts'].get(artifact) or sha256(target) != old_files.get(name):
                raise ValueError(f'catalog metadata changed: {component}/{name}')
            data = None
            if name in new_files:
                if new_files[name] != manifest['artifacts'].get(artifact) or sha256(candidate_dir / artifact) != new_files[name]:
                    raise ValueError(f'inconsistent candidate image catalog: {component}/{name}')
                data = (candidate_dir / artifact).read_bytes()
            _add(documents, target, old_files.get(name), data)
    _add(documents, marker, expected, candidate_file.read_bytes())
    return set(new['components'])


def prepare_sources(root, candidate_dir, manifest, sources_to_migrate):
    root, candidate_dir = Path(root), Path(candidate_dir)
    context = read_json(root / '.setup/runtime.json')
    sources = host_sources(root, context)
    external = set(context.get('policy_sources', {}))
    components = {item['name']: item for item in manifest['components']}
    policies = {key.split('/', 1)[1] for key in components if key.startswith('policy/')}
    sdk_version = components['rc-policy-sdk']['version']
    capabilities = set(manifest['capabilities'])
    requested = set(sources_to_migrate)
    if len(requested) != len(sources_to_migrate):
        raise ValueError('duplicate source migration request')
    documents, report = {}, []
    managed = _catalog_updates(documents, root, candidate_dir, manifest)
    for name in sorted(policies | external | requested):
        if name not in sources:
            raise ValueError(f'{name}: candidate source is not registered in the deployment')
        live = checked(sources[name].host_directory)
        source = read_json(live / 'config-state.json') if (live / 'config-state.json').exists() else {}
        version = source.get('config_schema_version', 0)
        if type(version) is not int or version < 0 or source and source.get('source_id') != name:
            raise ValueError(f'{name}: invalid private config-state.json')
        candidate_catalog = checked(candidate_dir / 'deployment/policy' / name)
        bundle = checked(candidate_dir / 'bundles' / name)
        if not bundle.exists():
            bundle = candidate_catalog if name in policies else live
        if name not in policies:
            bundle = live
        development = name in context.get('policy_dev', [])
        row = dict(source=name, external=name in external, development=development,
                   config_schema_version=version, migration_requested=name in requested)
        policy_path = live / 'policy.yaml'
        switch_update = None
        if policy_path.is_file():
            before = sha256(policy_path)
            original = load_yaml_config(policy_path)
            local_config = migrate_connector_switch_settings(original)
            if original != local_config and (name not in external or name in requested):
                switch_update = before, local_config
            validate_policy(local_config, name)
            if local_config.get('kind') == 'chain':
                for member in local_config['policies']:
                    if member not in sources:
                        raise ValueError(f'{name}: missing registered chain member {member}')
                if name in requested:
                    raise ValueError(f'{name}: native chain has no executable migration')
                report.append({**row, 'kind':'chain'})
                continue
        image = components.get('policy/' + name, {}).get('image_digest')
        if not (bundle / 'bundle.json').exists():
            if name in requested or name in policies:
                raise ValueError(f'{name}: missing candidate bundle')
            row['sdk_compatibility'] = 'legacy, checked by runtime handshake'
            row['mounts'] = _assets(live, live, root, context, development)
            report.append(row)
            continue
        target = load_bundle(bundle)
        _compatible(target, sdk_version, capabilities)
        row.update(policy_version=target.policy_version, required_sdk=target.sdk_requirement,
                   assets=list(target.assets), image_digest=image,
                   candidate_config_schema_version=target.config_schema_version)
        catalog_owned = 'policy/' + name in managed and live == root / 'policy' / name
        if not catalog_owned and (live / 'bundle.json').exists():
            current = load_bundle(live)
            _compatible(current, sdk_version, capabilities)
            row['bundle_metadata_changed'] = current != target
        row['mounts'] = _assets(candidate_catalog if catalog_owned else live, live, root, context, development)
        if version > target.config_schema_version:
            raise ValueError(f'{name}: candidate schema cannot read current configuration')
        if version < target.config_schema_version:
            if name not in requested or not target.migration_entry:
                raise ValueError(f'{name}: schema {version} requires an explicit compatible --migrate-source')
            _migration(documents, live, bundle, image, switch_update)
        elif switch_update:
            before, migrated = switch_update
            _add(documents, policy_path, before, render_yaml_config(policy_path, migrated))
        report.append(row)
    return documents, {'sources': report}
