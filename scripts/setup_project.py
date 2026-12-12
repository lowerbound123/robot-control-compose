#!/usr/bin/env python3
"""Prepare schema 3 configuration and images; never launch a controller or policy."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import uuid
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
SETUP_YAML_VERSION = '0.19.1'
sys.path[:0] = [str(ROOT/'src'), str(ROOT/'packages/policy-sdk/src')]

from config_files import configuration_updates, merge_rc_env, read_json, write_updates
from config_validation import validate_documents, load


def run_command(command, root, *, capture=False, env=None):
    return subprocess.run(command, cwd=root, check=True, text=True, env=env,
                          stdout=subprocess.PIPE if capture else None)


def select_policies(root, selected, *, sources=None):
    from robot_control import policy_catalog as catalog
    records = {r['id']:r for r in catalog.discover(Path(root)/'policy', sources=sources)}
    result = []
    for identity in selected:
        if identity not in records or not records[identity]['valid']:
            raise ValueError(f'{identity}: invalid or unconfigured policy')
        config = catalog.read_descriptor(records[identity]['directory'])['config']
        if config.get('kind') == 'chain':
            for member in config['policies']:
                if member not in result:
                    result.append(member)
        elif identity not in result:
            result.append(identity)
    return result


def additional_contexts(build):
    contexts = build.get('additional_contexts', {})
    return dict(item.split('=', 1) for item in contexts) if isinstance(contexts, list) else contexts


def build_fingerprint(build):
    value = dict(build)
    context = Path(value['context']).resolve()
    value['context'] = str(context)
    if 'dockerfile_inline' not in value:
        file = context / value.pop('dockerfile', 'Dockerfile')
        value['dockerfile_contents'] = hashlib.sha256(file.read_bytes()).hexdigest()
        ignore = Path(str(file) + '.dockerignore')
        if not ignore.is_file():
            ignore = context / '.dockerignore'
        value['effective_dockerignore'] = hashlib.sha256(ignore.read_bytes() if ignore.is_file() else b'').hexdigest()
    contexts = additional_contexts(value)
    effective = {}
    for name, location in contexts.items():
        folder = Path(location)
        if folder.is_dir():
            effective[name] = [(p.relative_to(folder).as_posix(), hashlib.sha256(p.read_bytes()).hexdigest())
                               for p in sorted(folder.rglob('*')) if p.is_file()]
        else:
            effective[name] = location
    value['additional_contexts'] = effective
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def docker_endpoint(root):
    endpoint = os.environ.get('DOCKER_HOST')
    if not endpoint:
        data = json.loads(run_command(['docker','context','inspect'],root,capture=True).stdout)
        endpoint = data[0]['Endpoints']['docker']['Host']
    parsed = urlparse(endpoint)
    if parsed.scheme != 'unix':
        raise ValueError('only a local Unix Docker endpoint is supported')
    path = Path(parsed.path).resolve()
    if not path.is_socket():
        raise ValueError('Docker endpoint is not a Unix socket')
    return str(path), path.stat().st_gid


def prepare_context(root, *, config_only):
    state = root / '.setup'
    if state.is_symlink():
        raise ValueError(f'{state}: symlink setup directory is not supported')
    state.mkdir(mode=0o700, exist_ok=True)
    path = state / 'runtime.json'
    old = read_json(path) if path.is_file() else {}
    if old.get('host_root') != str(root):
        old = {}
    socket, gid = docker_endpoint(root)
    identity = old.get('deployment_id') or uuid.uuid4().hex
    context = dict(version=3, deployment_id=identity, base_project=old.get('base_project', 'rc-'+identity[:12]),
        host_root=str(root), client_root='/workspace', rpc_volume=old.get('rpc_volume','rc-'+identity[:12]+'-rpc'),
        connector_rpc_volume=old.get('connector_rpc_volume', 'rc-'+identity[:12]+'-connector-rpc'),
        docker_socket=socket, docker_gid=gid, uid=os.getuid(), gid=os.getgid())
    if not config_only:
        context['daemon_id'] = run_command(['docker','info','--format','{{.ID}}'],root,capture=True).stdout.strip()
    elif old.get('daemon_id'):
        context['daemon_id'] = old['daemon_id']
    for key in ('policy_sources', 'policy_dev'):
        if key in old:
            context[key] = old[key]
    try:
        context['source_revision'] = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=root,
                                                             stderr=subprocess.DEVNULL, text=True).strip()
        context['source_dirty'] = bool(subprocess.check_output(['git', 'status', '--porcelain'], cwd=root,
                                                               stderr=subprocess.DEVNULL))
    except (OSError, subprocess.CalledProcessError):
        context.update(source_revision=None, source_dirty=None)
    return context


def policy_compose(root, identity, *, folder=None, development=False):
    folder = folder or root/'policy'/identity
    env_file = next((folder / name for name in ('deployment.env', 'deployment.env.example')
                     if (folder / name).is_file()), Path('/dev/null'))
    command = ['docker','compose','--project-directory',str(folder), '--env-file', str(env_file)]
    command += ['-f',str(folder/'compose.yaml')]
    if development:
        command += ['-f', str(folder / 'compose.dev.yaml')]
    return command


def prepare_images(root, policies, context, connectors=None, *, build_base=True, inspect_only=False):
    from compose_project import compose_command
    if build_base:
        run_command(compose_command(root,['build','ipc-anchor','robot-control']),root)
    if connectors is None:
        connectors = ('mock',) if build_base else ()
    for source in connectors:
        if source not in ('mock', 'acone', 'lift2', 'mujoco', 'isaacsim'):
            raise ValueError(f'unknown connector source: {source}')
        path = root / 'connector' / source / 'compose.yaml'
        if path.exists():
            run_command(['docker', 'compose', '--project-directory', str(path.parent), '--env-file', '/dev/null',
                         '-f', str(path), 'build', 'connector'], root)
    seen, images = {}, {}
    env = {k:v for k,v in os.environ.items() if k in ('PATH','HOME','LANG','DOCKER_HOST','DOCKER_CONTEXT','DOCKER_CERT_PATH','DOCKER_TLS_VERIFY')}
    env.update(RC_HOST_PROJECT_ROOT=str(root), RC_UID=str(context['uid']), RC_GID=str(context['gid']))
    from policy_setup import host_sources, policy_build_environment, prepare_sdk_wheels
    sources = host_sources(root, context)
    wheels_ready = False
    for identity in policies:
        folder = sources[identity].host_directory
        policy_build_environment(root, folder, env)
        command = policy_compose(root, identity, folder=folder, development=identity in context.get('policy_dev', ()))
        model = json.loads(run_command(command+['config','--format','json'],root,capture=True,env=env).stdout)
        if set(model.get('services',{})) != {'policy'}:
            raise ValueError(f'{identity}: expected exactly one service named policy')
        service = model['services']['policy']
        image = service.get('image')
        if not image:
            raise ValueError(f'{identity}: image must be explicit')
        images[identity] = image
        if inspect_only:
            continue
        build = service.get('build')
        if build:
            if 'sdk-wheels' in additional_contexts(build) and not wheels_ready:
                prepare_sdk_wheels(root)
                wheels_ready = True
            fingerprint = build_fingerprint(build)
            if image in seen and seen[image] != fingerprint:
                raise ValueError('same image tag has different effective build inputs')
            if image not in seen:
                run_command(command+['build','policy'],root,env=env)
            seen[image] = fingerprint
        else:
            try:
                run_command(['docker','image','inspect',image],root,capture=True)
            except subprocess.CalledProcessError:
                run_command(command+['pull','policy'],root,env=env)
    return images


def setup(root, policies=None, *, config_only=False, connectors=None, policy_sources=None, policy_dev=None):
    from robot_control.release_state import assert_writable, transaction_lock
    root = Path(root).resolve()
    with transaction_lock(root / 'state'):
        assert_writable(root / 'state')
        return _setup_locked(root, policies, config_only=config_only, connectors=connectors,
                             policy_sources=policy_sources, policy_dev=policy_dev)


def _setup_locked(root, policies, *, config_only, connectors, policy_sources, policy_dev):
    if sys.version_info < (3, 9):
        raise ValueError('setup requires Python 3.9+; select it with SETUP_PYTHON')
    if os.getuid() == 0:
        raise ValueError('run setup as the normal host user, not root')
    try:
        from ruamel.yaml import __version__ as yaml_version
    except ImportError:
        yaml_version = None
    if yaml_version != SETUP_YAML_VERSION:
        install = shlex.join([sys.executable, '-m', 'pip', 'install', '--require-hashes',
                              '--only-binary=:all:', '-r', str(root / 'requirements/setup.lock')])
        raise ValueError(f'宿主 Python 需要 ruamel.yaml=={SETUP_YAML_VERSION}，请手动运行\n{install}')
    from policy_setup import register_sources, mounts_override
    context = prepare_context(root, config_only=config_only)
    default, sources = register_sources(root, context, policy_sources, policy_dev)
    selected_sources = sources
    if policies is not None:
        from robot_control.yaml_config import load_yaml_config
        selected_sources = {}
        def include(name):
            if name not in sources:
                raise ValueError(f'{name}: unknown policy source')
            if name in selected_sources:
                return
            source = selected_sources[name] = sources[name]
            path = source.host_directory / 'policy.yaml'
            config = load_yaml_config(path if path.exists() else path.with_suffix('.yaml.example'))
            if config.get('kind') == 'chain':
                for member in config['policies']:
                    include(member)
        for name in policies:
            include(name)

    migrated_images = set()
    def migration_image(directory):
        identity = directory.name
        images = prepare_images(root, [identity], context, build_base=False, inspect_only=config_only)
        migrated_images.add(identity)
        # Freeze the exact immutable runtime selected for this migration.
        return json.loads(run_command(['docker','image','inspect', images[identity]], root, capture=True).stdout)[0]['Id']

    changes, documents = configuration_updates(root, sources=selected_sources, migration_image=migration_image)
    validate_documents(documents)
    # Global state is runtime data: initialize once, never merge/reset it.
    for relative, document in documents.items():
        if document.get('schema_version') == 3 and 'robot' in document:
            state_path = Path(relative).parent / document.get('global_state', {}).get('path', 'global.env')
            if not state_path.is_absolute() and '..' not in state_path.parts:
                target = root / state_path
                if not target.exists() and not any(path == target for path, _ in changes):
                    changes.append((target, b'# RC global state: one key=<JSON> per line.\n'))
    for source in selected_sources.values():
        template = source.host_directory / 'deployment.env.example'
        if template.is_file() and not template.with_suffix('').exists():
            changes.append((template.with_suffix(''),template.read_bytes()))
    override = mounts_override(root, context)
    changes.append((root/'.setup/policy-mounts.json', (json.dumps(override, indent=2)+'\n').encode()))
    env_path = root/'.env'
    existing = env_path.read_text() if env_path.exists() else ''
    changes.append((env_path,merge_rc_env((root/'.env.example').read_text(),existing,os.getuid(),os.getgid()).encode()))
    changes.append((root/'.setup/runtime.json',(json.dumps(context,indent=2)+'\n').encode()))
    managed = dict(RC_UID=context['uid'], RC_GID=context['gid'], RC_DEPLOYMENT_ID=context['deployment_id'],
                  RC_BASE_PROJECT=context['base_project'], RC_RPC_VOLUME=context['rpc_volume'],
                  RC_CONNECTOR_RPC_VOLUME=context['connector_rpc_volume'],
                  RC_HOST_PROJECT_ROOT=str(root), RC_DOCKER_SOCKET=context['docker_socket'], RC_DOCKER_GID=context['docker_gid'])
    # Single quotes make $ literal for Compose; do not shell-source this file.
    def quote(value):
        return "'"+str(value).replace("'", "\\'")+"'"
    changes.append((root/'.setup/base.env',''.join(f'{k}={quote(v)}\n' for k,v in managed.items()).encode()))
    write_updates(root, changes, source_directories=[s.host_directory for s in sources.values()])
    for name in ('outputs/runtime','snapshot'):
        (root/name).mkdir(parents=True,exist_ok=True)
    from robot_control import policy_catalog as catalog
    requested = policies if policies is not None else [r['id'] for r in catalog.discover(default, sources=sources) if r['valid']]
    selected=select_policies(root, requested, sources=sources)
    if not config_only:
        prepare_images(root, [name for name in selected if name not in migrated_images], context,
                       connectors=connectors, build_base=policies is None)
    print('配置已准备；基础启动仅 RC 和 ipc-anchor。' if config_only else '镜像与配置已准备；尚未启动容器。')
    return selected


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--policies', help='prepare only the named policies (comma-separated), reusing the base images; '
                        'omit to build the base images and all configured policies')
    parser.add_argument('--config-only',action='store_true')
    parser.add_argument('--connectors', help='comma-separated connector images to build; '
                        'defaults to mock when --policies is omitted, otherwise none')
    parser.add_argument('--policy-source', action='append', metavar='SOURCE=PATH',
                        help='register an external source (repeat for all explicit registrations)')
    parser.add_argument('--policy-dev', action='append', metavar='SOURCE',
                        help='load compose.dev.yaml for this source (repeat for all development sources)')
    parser.add_argument('--image-only', dest='policy_dev', action='store_const', const=[],
                        help='clear saved development overrides')
    parser.add_argument('--clear-policy-sources', dest='policy_source', action='store_const', const=[],
                        help='clear saved CLI registrations, retaining sources declared in RC configuration')
    args=parser.parse_args()
    try:
        setup(ROOT, None if args.policies is None else [p for p in args.policies.split(',') if p],config_only=args.config_only,
              policy_sources=args.policy_source, policy_dev=args.policy_dev,
              connectors=None if args.connectors is None else [p for p in args.connectors.split(',') if p])
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f'setup failed: {exc}',file=sys.stderr)
        raise SystemExit(1)


if __name__=='__main__':
    main()
