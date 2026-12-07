#!/usr/bin/env python3
"""Plan, activate and recover a local internal release using owner-aware quiescence."""
from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'scripts'), str(ROOT / 'packages/policy-sdk/src')]
from robot_control.release_state import (UpgradeTransaction, active_state, atomic_write, checked,
    pending, read_json, safe_name, sha256, sync_directory, transaction_lock, write_json)
from compose_project import compose_command, down


def file_hash(path):
    h = hashlib.sha256()
    with checked(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def candidate_manifest(path):
    path = checked(path.absolute())
    manifest = read_json(path)
    safe_name(manifest['release_id'])
    if (manifest.get('manifest_version') != 1 or manifest.get('distribution') != 'internal'
            or [manifest.get(k) for k in ('config_schema', 'bundle_version', 'wire_version', 'image_protocol_version')]
            != [3, 1, 1, 1]):
        raise ValueError('incompatible candidate manifest')
    import re
    images = {}
    for component in manifest['components']:
        if 'image_digest' in component:
            image = component['image_digest']
            if not re.fullmatch(r'sha256:[a-f0-9]{64}', image) or component['name'] in images:
                raise ValueError('invalid or duplicate component image digest')
            images[component['name']] = image
    if not {'robot-control', 'ipc-anchor', 'connector/mock', 'policy/example', 'policy/hold'} <= images.keys():
        raise ValueError('candidate is missing core images')
    for relative, expected in manifest['artifacts'].items():
        file = Path(relative)
        if file.is_absolute() or file_hash(checked(path.parent / file)) != expected:
            raise ValueError(f'candidate checksum differs: {file}')
    for required in ('images.tar', 'deployment/compose.release.yaml', 'deployment/licenses/manifest.json'):
        if required not in manifest['artifacts']:
            raise ValueError(f'missing verified artifact {required}')
    return manifest, images


def configuration_plan(root, assignments):
    from policy_migrations import config_document_path
    from policy_setup import host_sources
    sources = host_sources(root, read_json(root / '.setup/runtime.json'))
    documents = {}
    for assignment in assignments:
        location, sep, value = assignment.partition('=')
        source, colon, relative = location.partition(':')
        path = Path(relative)
        if (not sep or not colon or path.is_absolute() or not relative or '..' in path.parts
                or not config_document_path(path)):
            raise ValueError(f'invalid managed configuration path: {location}')
        base = root / 'configs' if source == '@rc' else sources[source].host_directory
        target = checked(base / path)
        if target in documents:
            raise ValueError(f'conflicting configuration writes: {target}')
        content = None if value == '-' else checked(Path(value).absolute()).read_bytes()
        if content is not None:
            from ruamel.yaml import YAML
            parsed = YAML(typ='safe').load(content)
            if not isinstance(parsed, dict):
                raise ValueError(f'{location}: expected configuration mapping')
            if path.name in ('policy.yaml', 'policy.yml'):
                from rc_policy_sdk.catalog import validate_policy
                validate_policy(parsed, source)
            elif source == '@rc' and path.name.startswith('rc.'):
                from config_validation import validate_rc
                validate_rc(parsed)
        documents[target] = sha256(target), content
    return documents


def socket_group(root, anchor_image):
    # Desktop Docker may translate the host socket GID at the VM boundary.
    # Inspect the mounted inode as the RC user before disturbing the old group.
    context = read_json(root / '.setup/runtime.json')
    mount = 'type=bind,src=' + context['docker_socket'] + ',dst=/socket,readonly'
    command = ['docker', 'run', '--rm', '--pull', 'never', '--network', 'none',
               '--user', f"{context['uid']}:{context['gid']}", '--mount', mount]
    group = int(subprocess.check_output([*command, '--entrypoint', 'python', anchor_image,
                '-c', 'import os; print(os.stat("/socket").st_gid)'], text=True))
    subprocess.run([*command, '--group-add', str(group), '--entrypoint', 'python', anchor_image, '-c',
        'import socket; s=socket.socket(socket.AF_UNIX); s.connect("/socket"); s.close()'], check=True)
    return str(group)


def prepare_images(path, images):
    # Validate/prefetch images before asking the current RC to quiesce.
    missing = any(subprocess.run(['docker', 'image', 'inspect', image], stdout=subprocess.DEVNULL,
                  stderr=subprocess.DEVNULL).returncode for image in images.values())
    if missing:
        subprocess.run(['docker', 'load', '-i', str(path.parent / 'images.tar')], check=True)
    subprocess.run(['docker', 'image', 'inspect', *images.values()], stdout=subprocess.DEVNULL, check=True)


def pin_catalog(root, manifest, canonical):
    """Pin a content-verified inode for the lifetime of an installed release."""
    key = 'deployment/release/image-catalog.json'
    if key not in manifest['artifacts']:
        return
    content = checked(canonical).read_bytes()
    if hashlib.sha256(content).hexdigest() != manifest['artifacts'][key]:
        raise ValueError('image catalog differs from its release')
    folder = checked(root / 'state/catalogs' / safe_name(manifest['release_id']))
    snapshot = folder / 'image-catalog.json'
    if not checked(snapshot).exists():
        atomic_write(snapshot, content)
    elif snapshot.read_bytes() != content:
        raise ValueError('installed release image catalog changed')
    mount = dict(type='bind', source=str(snapshot), target='/workspace/release/image-catalog.json',
                 read_only=True, bind={'create_host_path': False})
    overlay = {'services': {'robot-control': {'volumes': [mount]}}}
    if not checked(folder / 'mount.json').exists():
        write_json(folder / 'mount.json', overlay)
    elif read_json(folder / 'mount.json') != overlay:
        raise ValueError('installed catalog mount differs')
    sync_directory(folder.parent)


def install_candidate(root, path, manifest, images):
    gid = socket_group(root, images['ipc-anchor'])
    # A canonical catalog can be atomically replaced during both directions of
    # a switch. A Docker Desktop single-file bind may retain that previous inode.
    canonical = checked(root / 'release/image-catalog.json')
    if canonical.exists():
        previous = active_state(root / 'state')
        if previous:
            old = read_json(root / 'releases' / safe_name(previous['release_id']) / 'manifest.json')
            pin_catalog(root, old, canonical)
        pin_catalog(root, manifest, path.parent / 'deployment/release/image-catalog.json')
    folder = checked(root / 'releases' / safe_name(manifest['release_id']))
    if folder.exists():
        if read_json(folder / 'manifest.json') != manifest:
            raise ValueError('release id collision')
        return
    temp = checked(folder.parent / ('.install-' + uuid.uuid4().hex))
    temp.mkdir(parents=True, mode=0o700)
    write_json(temp / 'manifest.json', manifest)
    atomic_write(temp / 'compose.release.yaml', (path.parent / 'deployment/compose.release.yaml').read_bytes())
    override = {'services': {name: dict(image=images[name], pull_policy='never')
                              for name in ('robot-control', 'ipc-anchor')}}
    override['services']['robot-control']['group_add'] = [gid]
    override['services']['robot-control']['volumes'] = [dict(type='bind', source=str(folder / 'manifest.json'),
        target='/opt/robot-control/release.json', read_only=True, bind={'create_host_path': False})]
    write_json(temp / 'images.json', override)
    temp.rename(folder)
    sync_directory(folder.parent)


def verify_paused(root):
    # Query the new RC from its exact base container. Use the configured MCP token
    # inside the container, without copying credentials into commands or reports.
    from compose_project import compose_command
    probe = """import json, os, urllib.request
req = urllib.request.Request('http://127.0.0.1:4000/health')
token = os.environ.get('ROBOT_CONTROL_MCP_TOKEN')
if token: req.add_header('Authorization','Bearer '+token)
print(json.load(urllib.request.urlopen(req, timeout=2))['state'])"""
    command = compose_command(root, ['exec', '-T', 'robot-control', 'python3', '-c', probe])
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=5)
        except subprocess.TimeoutExpired:
            continue
        if result.returncode == 0:
            state = result.stdout.strip()
            if state == 'paused':
                return
            if state in ('fault', 'running'):
                raise RuntimeError(f'candidate verification observed {state}')
        time.sleep(.5)
    raise TimeoutError('candidate did not reach paused readiness')


def quiesce(root):
    if down(root, ['down', '--remove-orphans']):
        raise RuntimeError('quiescence requires clean exit proofs; retained recovery records')


def start(root):
    subprocess.run(compose_command(root, ['up', '-d', '--no-build']), check=True)
    verify_paused(root)


def resume(root, upgrades, tx):
    stage = upgrades.journal(tx)['stage']
    if stage == 'PREPARED':
        quiesce(root)
        upgrades.quiesced(tx)
        stage = 'QUIESCED'
    if stage == 'QUIESCED':
        upgrades.commit(tx)
        stage = 'CONFIG_COMMITTED'
    if stage == 'CONFIG_COMMITTED':
        upgrades.activate(tx)
        stage = 'ACTIVATED'
    if stage == 'ACTIVATED':
        start(root)
    elif stage in ('ROLLBACK_PENDING', 'ROLLBACK_QUIESCED', 'RESTORED'):
        if stage == 'ROLLBACK_PENDING':
            quiesce(root)
            upgrades.rollback_quiesced(tx)
        if stage != 'RESTORED':
            upgrades.restore(tx)
        if active_state(upgrades.root) is not None:
            start(root)
    elif stage not in ('VERIFIED', 'ROLLED_BACK'):
        raise RuntimeError(f'unknown recovery stage {stage}')
    upgrades.verified(tx)


def plan(root, args, manifest, images):
    from upgrade_sources import prepare_sources
    sources, report = prepare_sources(root, args.candidate.absolute().parent, manifest, args.migrate_source)
    documents = configuration_plan(root, args.config)
    conflicts = sources.keys() & documents.keys()
    if conflicts:
        raise ValueError(f'conflicting configuration writes: {sorted(map(str, conflicts))}')
    documents.update(sources)
    context = read_json(root / '.setup/runtime.json')
    overrides = context.get('policy_dev', [])
    preview = UpgradeTransaction(root / 'state').preview(documents)
    for row, (file, (_, content)) in zip(preview, documents.items()):
        old = file.read_bytes() if file.exists() else b''
        row['changed_lines'] = [h.decode() for h in difflib.diff_bytes(difflib.unified_diff,
            old.splitlines(), (content or b'').splitlines(), n=0) if h.startswith(b'@@')]
    print(json.dumps(dict(release_id=manifest['release_id'], images=images, development_overrides=overrides,
                          configurations=preview, preflight=report), indent=2))
    return documents, overrides


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group(required=True)
    for name in ('plan', 'apply', 'recover', 'rollback'):
        actions.add_argument('--' + name, action='store_true')
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--candidate', type=Path)
    parser.add_argument('--migrate-source', action='append', default=[], metavar='SOURCE')
    parser.add_argument('--config', action='append', default=[], metavar='SOURCE:RELATIVE=FILE')
    args = parser.parse_args()
    root = checked(args.root.resolve())
    upgrades = UpgradeTransaction(root / 'state')
    if args.plan or args.apply:
        if args.candidate is None:
            parser.error('--candidate manifest.json is required')
        manifest, images = candidate_manifest(args.candidate)
        if args.plan:
            plan(root, args, manifest, images)
            return
    with transaction_lock(upgrades.root):
        if args.apply:
            from robot_control.release_state import assert_writable
            assert_writable(upgrades.root)
            prepare_images(args.candidate.absolute(), images)
            documents, overrides = plan(root, args, manifest, images)
            install_candidate(root, args.candidate.absolute(), manifest, images)
            active = active_state(upgrades.root)
            if active and active['release_id'] == manifest['release_id'] and not documents and not pending(upgrades.root):
                return
            tx = upgrades.prepare(manifest['release_id'], documents, overrides=overrides, previous=active)
        else:
            tx = pending(upgrades.root)
            if args.rollback:
                tx = tx or (active_state(upgrades.root) or {}).get('transaction')
                if tx:
                    upgrades.begin_rollback(tx)
            if not tx:
                raise ValueError('no transaction to recover or roll back')
        try:
            resume(root, upgrades, tx)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as failure:
            journal = upgrades.journal(tx)
            if journal['stage'] == 'ACTIVATED' and journal['previous'] is not None:
                upgrades.begin_rollback(tx)
                resume(root, upgrades, tx)
                raise RuntimeError(f'candidate verification failed; previous release restored: {failure}') from failure
            raise


if __name__ == '__main__':
    try:
        main()
    except (KeyError, ValueError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        sys.exit(f'release: {exc}')
