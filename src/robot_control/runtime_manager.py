"""Dynamic single-policy Compose projects. No robot or UI work occurs here."""
from __future__ import annotations

from dataclasses import asdict
import fcntl
import json
import math
import os
from pathlib import Path
import subprocess
import signal
import time
import uuid

from rc_policy_sdk.catalog import socket_path
from .config import atomic_json
from .runtime_spec import LABEL, DeploymentSpec, DeploymentHandle, ContainerExitProof, map_host_path, project_name
from .connector_runtime import ConnectorRuntime
from .deployment_profile import DeploymentProfile, release_image


class BlockedCleanup(RuntimeError):
    pass


class BlockedInfrastructure(RuntimeError):
    pass


def remaining(deadline):
    value = deadline - time.monotonic()
    if value <= 0:
        raise TimeoutError('runtime deadline exceeded')
    return value


def source_path(value, kind):
    if not isinstance(value, str) or not value.startswith('/') or '..' in Path(value).parts:
        raise ValueError(f'{kind}: require an absolute container path without ..')
    return str(Path(value))


def validate_source_mounts(roots, mounts):
    for root in roots:
        enclosing = [m for m in mounts if Path(root).is_relative_to(m['target'])]
        effective = max(enclosing, key=lambda m: len(Path(m['target']).parts), default=None)
        if effective is None or effective['type'] != 'bind' or not effective.get('read_only'):
            raise ValueError(f'source requires a read-only bind at {root}')
        # A nested mount overrides its ancestor, including a single SDK file.
        if any(Path(m['target']).is_relative_to(root) and not m.get('read_only') for m in mounts):
            raise ValueError(f'source has a writable mount override inside {root}')


def docker_command(args, *, timeout, env=None, cwd=None, cancel=None, compose_stderr=None):
    deadline = time.monotonic() + timeout
    process = subprocess.Popen(['docker', *args], cwd=cwd, env=env, text=True,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    try:
        while True:
            if cancel is not None and cancel.is_set():
                raise RuntimeError('Docker command cancelled; creation outcome requires reconciliation')
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError('Docker command deadline exceeded')
            try:
                stdout, stderr = process.communicate(timeout=min(.05, left))
                break
            except subprocess.TimeoutExpired:
                continue
    except BaseException as exc:
        # Stop the CLI/plugin group, not daemon-managed containers. The durable
        # creation intent survives and must be reconciled even after cancellation.
        try:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            _, stderr = process.communicate(timeout=.2)
        except subprocess.TimeoutExpired:
            try: os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError: pass
            _, stderr = process.communicate(timeout=.5)
        if not isinstance(exc, (TimeoutError, RuntimeError)):
            raise
        failure = exc
    else:
        if not process.returncode:
            return stdout
        failure = RuntimeError(f'Docker {args[0]} failed (exit {process.returncode})')
    if stderr:
        if args[0] == 'compose' and compose_stderr is not None:
            compose_stderr(stderr)
        failure.args = (f'{failure}\n{stderr}',)
    raise failure


class ComposeRuntimeManager(ConnectorRuntime):
    def __init__(self, context, state_dir, *, run_id=None, runner=docker_command):
        self.context = dict(context)
        self.state_dir = Path(state_dir)
        self.run_id = run_id or uuid.uuid4().hex
        self.runner = runner
        self.handles = {}
        self.authority = object()
        self._lock_file = None
        self.anchor_id = None
        self.anchor_epoch = None
        self.daemon_id = context.get('daemon_id')
        self.cleanup_forced = False
        self.phase = 'EMPTY'
        self.target = None
        self.error = None

    @classmethod
    def from_file(cls, path, state_dir=None, **kwargs):
        context = json.loads(Path(path).read_text())
        return cls(context, state_dir or Path(context['client_root'])/'outputs/runtime', **kwargs)

    def _run(self, args, deadline, *, cancel=None, **kwargs):
        if cancel is not None:
            if cancel.is_set():
                raise RuntimeError('Docker command cancelled')
            kwargs['cancel'] = cancel
        return self.runner(args, timeout=remaining(deadline), **kwargs)

    def _save(self, handle):
        self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        atomic_json(self.state_dir / f'{handle.project}.json', asdict(handle))
        self.handles[handle.project] = handle

    def attempt_handle(self, identity, generation):
        project = project_name(self.context['deployment_id'], identity, self.run_id, generation)
        return self.handles.get(project)

    def acquire(self, deadline):
        if self._lock_file is not None:
            return
        self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        lock = (self.state_dir / 'deployment.lock').open('a+')
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            lock.close()
            raise BlockedCleanup('deployment already has an active lifecycle owner') from None
        self._lock_file = lock
        actual = self._run(['info', '--format', '{{.ID}}'], deadline).strip()
        if self.daemon_id and actual != self.daemon_id:
            raise BlockedInfrastructure('Docker daemon identity changed')
        self.daemon_id = actual

    def release(self):
        if self._lock_file is not None:
            self._lock_file.close()
            self._lock_file = None

    def _ids(self, labels, deadline, *, cancel=None):
        args = ['ps', '-aq', '--no-trunc']
        for key, value in labels.items():
            args.extend(['--filter', f'label={key}={value}'])
        return self._run(args, deadline, cancel=cancel).split()

    def _inspect(self, ids, deadline, *, cancel=None):
        return json.loads(self._run(['inspect', *ids], deadline, cancel=cancel)) if ids else []

    def check_daemon(self, deadline):
        actual = self._run(['info', '--format', '{{.ID}}'], deadline).strip()
        if actual != self.daemon_id:
            raise BlockedInfrastructure('Docker daemon identity changed; old resources cannot be proved absent')

    def check_external_networks(self, model, deadline, cancel):
        names = [network.get('name', key) for key, network in model.get('networks', {}).items()
                 if network.get('external')]
        if names:
            self._run(['network', 'inspect', '--format', '{{.Name}}', '--', *names], deadline, cancel=cancel)

    def check_infrastructure(self, deadline, *, cancel=None):
        actual = self._run(['info', '--format', '{{.ID}}'], deadline, cancel=cancel).strip()
        if actual != self.daemon_id:
            raise BlockedInfrastructure('Docker daemon identity changed')
        project = self.context['base_project']
        def service(name):
            ids = self._ids({'com.docker.compose.project':project,'com.docker.compose.service':name}, deadline, cancel=cancel)
            if len(ids) != 1:
                raise BlockedInfrastructure(f'{name}: expected one base container')
            item = self._inspect(ids, deadline, cancel=cancel)[0]
            if not item['State'].get('Running'):
                raise BlockedInfrastructure(f'{name}: base container is not running')
            return item
        anchor, rc = service('ipc-anchor'), service('robot-control')
        self.rc_container_id = rc['Id']
        identity = anchor['Id']
        epoch = anchor['State'].get('StartedAt')
        from datetime import datetime
        import re
        def started(value):
            if not isinstance(value,str):
                raise BlockedInfrastructure('base IPC generation is unavailable')
            value = re.sub(r'\.(\d+)',lambda m:'.'+m[1][:6].ljust(6,'0'),value)
            return datetime.fromisoformat(value.replace('Z','+00:00'))
        if started(epoch) > started(rc['State'].get('StartedAt')):
            raise BlockedInfrastructure('anchor restarted after RC joined IPC; recreate both')
        if self.anchor_epoch is not None and epoch != self.anchor_epoch:
            raise BlockedInfrastructure('anchor IPC generation changed; recreate RC plus anchor')
        if anchor['HostConfig'].get('IpcMode') != 'shareable' or rc['HostConfig'].get('IpcMode') != 'container:' + identity:
            raise BlockedInfrastructure('RC/anchor IPC mismatch; recreate RC and anchor together')
        if self.anchor_id is not None and identity != self.anchor_id:
            raise BlockedInfrastructure('anchor changed; recreate RC and anchor together')
        self.anchor_id = identity
        self.anchor_epoch = epoch
        return identity

    def prepare_spec(self, record, *, deadline, cancel=None, profile=None):
        anchor = self.check_infrastructure(deadline, cancel=cancel)
        identity = record.instance_id
        directory = record.directory
        if profile is None:
            profile = DeploymentProfile.for_source(directory, record.source_id in self.context.get("policy_dev", ()))
        env = dict({k:v for k,v in os.environ.items() if k in ('PATH','HOME','LANG','DOCKER_HOST','DOCKER_CONTEXT','DOCKER_CERT_PATH','DOCKER_TLS_VERIFY')}, RC_HOST_PROJECT_ROOT=self.context['host_root'],
                   RC_HOST_POLICY_DIR=map_host_path(directory, directory, self.context),
                   RC_SDK_WHEELS=str(Path(self.context['host_root']) / '.setup/sdk-wheels'),
                   RC_IPC_ANCHOR_ID=anchor, RC_RPC_VOLUME=self.context['rpc_volume'],
                   RC_UID=str(self.context['uid']), RC_GID=str(self.context['gid']))
        command = ['compose', '--project-directory', str(directory)]
        env_file = directory / 'deployment.env'
        command += ['--env-file', str(env_file) if env_file.is_file() else '/dev/null']
        for compose_file in profile.compose_files:
            command += ['-f', str(compose_file)]
        command += ['config', '--format', 'json', '--no-path-resolution']
        model = json.loads(self._run(command, deadline, env=env, cwd=directory, cancel=cancel))
        services = model.get('services', {})
        if set(services) != {'policy'}:
            raise ValueError('policy compose.yaml must contain exactly one service named policy')
        self.check_external_networks(model, deadline, cancel)
        service = services['policy']
        if service.get('depends_on') or service.get('pid') == 'host' or service.get('privileged'):
            raise ValueError('sidecars, host PID and privileged policies are not supported')
        image = service.get('image')
        if not isinstance(image, str) or not image:
            raise ValueError('policy must name a prepared image')
        if profile.mode == 'image':
            image = release_image(record.source_id, image)
        image_id = json.loads(self._run(['image', 'inspect', image], deadline, cancel=cancel))[0]['Id']
        service.pop('build', None)
        service.pop('profiles', None)
        service.pop('container_name', None)
        service.pop('pull_policy', None)
        service['image'] = image_id
        service['restart'] = 'no'
        service['ipc'] = 'container:' + anchor
        service['user'] = f"{self.context['uid']}:{self.context['gid']}"
        target = profile.policy_root
        sdk = '/workspace/packages/policy-sdk/src'
        mounts = []
        for mount in service.get('volumes', []):
            if not isinstance(mount, dict):
                raise ValueError('Compose must normalize volume entries')
            mount['target'] = source_path(mount['target'], 'mount target')
            if mount['target'] == '/run/robot-control' or (profile.mode == 'source' and mount['target'] in (target, sdk)):
                continue
            if mount['type'] != 'bind':
                raise ValueError('only policy binds and the external RPC volume are supported')
            mount['source'] = map_host_path(mount['source'], directory, self.context)
            if (mount['target'].startswith('/run/') or mount['target'].startswith('/var/run/') or
                    mount['source'].endswith('.sock') or mount['source'] in ('/', '/run', '/var/run')):
                raise ValueError('policy may not mount the Docker API or host runtime sockets')
            mount['bind'] = {'create_host_path':False}
            mounts.append(mount)
        mounts.append(dict(type='volume', source='rpc', target='/run/robot-control'))
        service['volumes'] = mounts
        environment = service['environment'] = dict(service.get('environment', {}), HOME='/tmp', RC_POLICY_ID=identity)
        command = ['--host-id', identity, '--source-policy-id', record.source_id, '--socket', socket_path(identity)]
        if profile.mode == 'image':
            service['entrypoint'] = ['python', '-m', 'rc_policy_sdk.host']
            service['command'] = [*command, '--policy-directory', target]
        else:
            mounts.extend([dict(type='bind', source=str(Path(self.context['host_root']) / 'packages/policy-sdk/src'),
                                target=sdk, read_only=True, bind={'create_host_path': False}),
                           dict(type='bind', source=map_host_path(directory, directory, self.context),
                                target=target, read_only=True, bind={'create_host_path': False})])
            service['entrypoint'] = ['python', sdk + '/rc_policy_sdk/source.py', '--module', 'rc_policy_sdk.host']
            service['command'] = [*command, '--policy-root', str(Path(target).parent)]
            sources = json.loads(environment.get('RC_SOURCE_MODULES') or '{}')
            if not isinstance(sources, dict):
                raise ValueError('RC_SOURCE_MODULES must be a JSON object')
            sources['rc_policy_sdk'] = sdk
            for name, root in sources.items():
                if not isinstance(name, str) or not name.isidentifier():
                    raise ValueError('source declarations require module names and absolute paths')
                sources[name] = source_path(root, f'{name} source')
            validate_source_mounts([*sources.values(), target], mounts)
            environment['RC_SOURCE_MODULES'] = json.dumps(sources)
            environment['PYTHONPATH'] = ':'.join(filter(None, (sdk, environment.get('PYTHONPATH'))))
        environment['PYTHONPYCACHEPREFIX'] = '/tmp/rc-pycache'
        service['healthcheck'] = {'disable':True}  # Manager performs the identity-bearing handshake.
        model['volumes'] = {'rpc':{'external':True,'name':self.context['rpc_volume']}}
        for key in ('configs', 'secrets', 'include'):
            if model.get(key):
                raise ValueError(f'{key}: use policy-owned bind files')
        return DeploymentSpec(identity, str(directory), record.version, json.dumps(record.runtime_config),
                              json.dumps(model), image_id, anchor, socket_path(identity), self.anchor_epoch or "")

    def start(self, spec, generation, cancel, deadline):
        if cancel.is_set():
            raise RuntimeError('policy start cancelled')
        if self.check_infrastructure(deadline, cancel=cancel) != spec.anchor_id:
            raise BlockedInfrastructure('anchor changed after preflight')
        if (self.anchor_epoch or '') != spec.anchor_epoch:
            raise BlockedInfrastructure('anchor IPC generation changed after preflight')
        model = json.loads(spec.model_json)
        self.check_external_networks(model, deadline, cancel)
        handle = DeploymentHandle(self.context['deployment_id'], self.daemon_id, spec.policy_id,
            self.run_id, generation, project_name(self.context['deployment_id'],
                ('connector:' if spec.kind == 'connector' else '') + spec.policy_id, self.run_id, generation),
            spec.anchor_id, spec.socket, anchor_epoch=spec.anchor_epoch, kind=spec.kind, connector_journal=spec.connector_journal)
        handle.image_digest = spec.image_id
        handle.bind_mounts = [{key: mount.get(key) for key in ('source', 'target', 'read_only')}
                              for mount in model['services'][spec.kind].get('volumes', [])
                              if mount.get('type') == 'bind']
        self._save(handle)  # Persist intent before the first mutating daemon request.
        model['name'] = handle.project
        # `compose config` has already expanded even implicit network names
        # using the source directory. Each occurrence owns its own networks;
        # external references deliberately keep their shared configured name.
        for name, network in model.get('networks', {}).items():
            if not network.get('external'):
                network['name'] = f'{handle.project}_{name}'
        service = model['services'][spec.kind]
        service['labels'] = {**service.get('labels', {}), **handle.labels()}
        service['environment'].update(RC_DEPLOYMENT_ID=handle.deployment_id, RC_RUN_ID=handle.run_id,
                                      RC_GENERATION=str(generation))
        snapshot = self.state_dir / (handle.project + '.compose.json')
        atomic_json(snapshot, model)
        os.chmod(snapshot, 0o600)
        handle.phase = 'creating'
        handle.uncertain = True
        self._save(handle)
        try:
            self._run(['compose', '-p', handle.project, '-f', str(snapshot), 'create', '--no-build', '--pull', 'never'], deadline, cancel=cancel)
            ids = self._ids(handle.labels(), deadline, cancel=cancel)
            if len(ids) != 1:
                raise BlockedCleanup('create did not yield exactly one owned policy container')
            handle.container_id = ids[0]
            handle.resources = ids
            handle.uncertain = False
            handle.phase = 'created'
            self._save(handle)
            if cancel.is_set():
                raise RuntimeError('policy start cancelled')
            self._run(['start', handle.container_id], deadline, cancel=cancel)
            handle.phase = 'running'
            self._save(handle)
            return handle
        except BaseException as exc:
            if handle.uncertain:
                handle.create_error = str(exc)
            self._save(handle)
            raise

    def wait_ready(self, handle, cancel, deadline):
        from .host_client import HostClient
        last = None
        while remaining(deadline):
            if cancel.is_set():
                raise RuntimeError('policy readiness cancelled')
            try:
                expected = dict(deployment_id=handle.deployment_id, run_id=handle.run_id, generation=handle.generation)
                client = HostClient.get(handle.socket, handle.policy_id, expected=expected, connect_timeout=min(3, remaining(deadline)))
                handle.host_instance_id = client.instance_id
                self._save(handle)
                return client
            except (OSError, RuntimeError, ValueError, EOFError) as exc:
                last = exc
            ids = self._ids(handle.labels(), deadline, cancel=cancel)
            if ids != [handle.container_id]:
                raise RuntimeError('policy container disappeared before handshake')
            if not self._inspect(ids, deadline, cancel=cancel)[0]['State']['Running']:
                raise RuntimeError('policy container exited before handshake')
            cancel.wait(min(.05, remaining(deadline)))
        raise TimeoutError(f'policy readiness failed: {last}')

    def reconcile_owned(self, deadline):
        self.check_daemon(deadline)
        for path in self.state_dir.glob('rcp-*.json'):
            if path.name.endswith('.compose.json'):
                continue
            handle = DeploymentHandle(**json.loads(path.read_text()))
            if handle.deployment_id != self.context['deployment_id'] or handle.daemon_id != self.daemon_id:
                raise BlockedCleanup('runtime journal ownership mismatch')
            self.handles[handle.project] = handle
        ids = self._ids({LABEL+'deployment':self.context['deployment_id']}, deadline)
        for item in self._inspect(ids, deadline):
            labels = item['Config']['Labels']
            project = labels.get(LABEL+'project')
            handle = self.handles.get(project)
            if handle is None:
                raise BlockedCleanup('owned container has no durable creation intent')
            self._verify(item, handle)
            if handle.container_id and handle.container_id != item['Id']:
                raise BlockedCleanup('multiple containers in a single-policy generation')
            handle.container_id = item['Id']
            handle.resources = [item['Id']]
            handle.uncertain = False
            self._save(handle)
        return [h for h in self.handles.values() if h.phase != 'removed']

    def _verify(self, item, handle):
        labels = item['Config'].get('Labels', {})
        if any(labels.get(key) != value for key,value in handle.labels().items()):
            raise BlockedCleanup('container ownership mismatch')
        if item['HostConfig'].get('IpcMode') != 'container:' + handle.anchor_id:
            raise BlockedCleanup('container IPC ownership mismatch')
        if handle.daemon_id != self.daemon_id:
            raise BlockedCleanup('daemon ownership mismatch')

    def stop_and_remove(self, handle, deadline):
        self.check_daemon(deadline)
        forced = handle.cleanup_forced
        # A successful unfiltered list distinguishes absence from a daemon failure.
        all_ids = self._ids({}, deadline)
        owned = self._ids(handle.labels(), deadline)
        if handle.container_id and handle.container_id in all_ids and handle.container_id not in owned:
            raise BlockedCleanup('container ownership mismatch')
        if not handle.container_id and owned:
            if len(owned) != 1:
                raise BlockedCleanup('unexpected policy container count')
            handle.container_id = owned[0]
            handle.uncertain = False
            self._save(handle)
        if handle.uncertain:
            message = f'{handle.kind} {handle.policy_id} ({handle.project}): create outcome unknown; retain intent and retry reconciliation before any new start'
            if handle.create_error:
                message += '\n' + handle.create_error
            raise BlockedCleanup(message)
        for cid in dict.fromkeys([*owned, *([handle.container_id] if handle.container_id in all_ids else [])]):
            item = self._inspect([cid], deadline)[0]
            self._verify(item, handle)
            if item['State'].get('Running'):
                # Docker accepts whole seconds: truncating a positive short
                # budget to zero immediately kills a normally exiting driver.
                # The CLI call remains bounded by the same absolute deadline.
                grace = min(5, math.ceil(remaining(deadline) / 2))
                try:
                    self._run(['stop', '--time', str(grace), cid], deadline)
                except Exception:
                    forced = True
                    self._run(['kill', cid], deadline)
                item = self._inspect([cid], deadline)[0]
                forced |= item['State'].get('ExitCode') in (137, 143)
            if item['State'].get('Running') or item['State'].get('Dead'):
                raise BlockedCleanup('container exit not confirmed')
            if handle.kind == 'connector' and item['State'].get('ExitCode', 0) != 0:
                forced = True
            self._run(['rm', cid], deadline)
        if self._ids(handle.labels(), deadline) or handle.container_id in self._ids({}, deadline):
            raise BlockedCleanup('container removal not confirmed')
        networks = self._run(['network','ls','-q','--filter',f'label=com.docker.compose.project={handle.project}'], deadline).split()
        if networks:
            self._run(['network','rm',*networks], deadline)
        self.check_daemon(deadline)
        handle.cleanup_forced = forced
        handle.phase = 'removed'
        self._save(handle)
        (self.state_dir / (handle.project + '.compose.json')).unlink(missing_ok=True)
        self.cleanup_forced |= forced
        return ContainerExitProof(handle.deployment_id, handle.daemon_id, handle.policy_id, handle.run_id,
            handle.generation, handle.container_id, handle.host_instance_id, True, forced, self.authority)

    def cleanup_owned(self, deadline, *, include_connectors=True):
        errors = []
        for handle in self.reconcile_owned(deadline):
            if handle.kind == 'connector' and not include_connectors: continue
            try:
                self.stop_and_remove(handle, deadline)
            except Exception as exc:
                errors.append(str(exc))
        if errors:
            self.phase = 'BLOCKED_CLEANUP'
            raise BlockedCleanup('; '.join(errors))
        if include_connectors: self.record_connector_orphans()

    def record_pool(self, pool_id, *, reader_container_id=None):
        import re
        if not re.fullmatch(r'[0-9a-f]{12}',pool_id):
            raise ValueError('invalid shared image pool identity')
        atomic_json(self.state_dir / f'pool-{pool_id}.json', dict(version=3, pool_id=pool_id,
            deployment_id=self.context['deployment_id'], daemon_id=self.daemon_id,
            run_id=self.run_id, anchor_id=self.anchor_id, anchor_epoch=self.anchor_epoch,
            **({'reader_container_id': reader_container_id} if reader_container_id else {})))

    def forget_pool(self, pool_id):
        (self.state_dir / f'pool-{pool_id}.json').unlink(missing_ok=True)

    def pool_records(self):
        import re
        records=[]
        for path in self.state_dir.glob('pool-*.json'):
            data=json.loads(path.read_text())
            if (data.get('version')!=3 or data.get('deployment_id')!=self.context['deployment_id'] or
                    data.get('daemon_id')!=self.daemon_id or not isinstance(data.get('pool_id'),str) or
                    not re.fullmatch(r'[0-9a-f]{12}',data['pool_id']) or
                    path.name!=f"pool-{data['pool_id']}.json"):
                raise BlockedCleanup('image pool journal ownership mismatch')
            records.append((path,data))
        return records

    def recover_pools(self, deadline):
        # Invoked only after container and external-owner cleanup. Old RC pools
        # otherwise survive SIGKILL when the shareable anchor is kept alive.
        import mmap
        import re
        from rc_policy_sdk import posix_shm
        from rc_policy_sdk.images import _HEADER
        from .external import ExternalResources
        for path,data in self.pool_records():
            remaining(deadline)
            if data['anchor_id']!=self.anchor_id or data.get('anchor_epoch')!=self.anchor_epoch:
                if data['anchor_id'] in self._ids({},deadline):
                    raise BlockedInfrastructure('old image pool anchor remains; recreate RC plus anchor')
                path.unlink()
                continue
            reader = data.get('reader_container_id')
            if reader and reader in self._ids({}, deadline):
                state = self._inspect([reader], deadline)[0]['State']
                if state.get('Running') or state.get('Dead'):
                    raise BlockedCleanup('connector image reader container exit is unconfirmed')
            if not Path('/dev/shm').is_dir():
                raise BlockedCleanup('pool recovery requires the original Linux IPC namespace')
            descriptors=[]
            for entry in Path('/dev/shm').iterdir():
                remaining(deadline)
                if not re.fullmatch('rc'+data['pool_id']+r'[0-9a-f]{10}',entry.name):
                    continue
                segment=posix_shm.open_readonly('/'+entry.name)
                try:
                    if segment.size<_HEADER.size:
                        raise BlockedCleanup('invalid orphan image segment')
                    with mmap.mmap(segment.fd,_HEADER.size,access=mmap.ACCESS_READ) as mapping:
                        size,frame=_HEADER.unpack(mapping[:])
                    descriptors.append(dict(shm_name='/'+entry.name,pool_id=data['pool_id'],nbytes=size,frame_id=frame))
                finally:
                    segment.close_fd()
            ExternalResources._reclaim_segments(descriptors,deadline)
            path.unlink()

    def finish_pool_namespace_cleanup(self, removed_anchors):
        for path,data in self.pool_records():
            if data['anchor_id'] not in removed_anchors:
                raise BlockedCleanup('image pool anchor removal unconfirmed')
            path.unlink()

    def record_global(self, identity, ipc_directory):
        atomic_json(self.state_dir / f'global-{identity}.json', dict(
            version=1, store_id=identity, deployment_id=self.context['deployment_id'], daemon_id=self.daemon_id,
            run_id=self.run_id, anchor_id=self.anchor_id, anchor_epoch=self.anchor_epoch,
            lock_path=str(Path(ipc_directory) / f'global-{identity}.lock')))

    def global_records(self):
        import re
        records = []
        for path in self.state_dir.glob('global-*.json'):
            data = json.loads(path.read_text())
            identity = data.get('store_id')
            if (data.get('version') != 1 or data.get('deployment_id') != self.context['deployment_id']
                    or data.get('daemon_id') != self.daemon_id or not isinstance(identity, str)
                    or not re.fullmatch('[0-9a-f]{24}', identity) or path.name != f'global-{identity}.json'
                    or Path(data.get('lock_path', '')).name != f'global-{identity}.lock'
                    or Path(data['lock_path']).parent not in (Path('/run/robot-control'), self.state_dir.parent / 'ipc')):
                raise BlockedCleanup('global state journal ownership mismatch')
            records.append((path, data))
        return records

    def recover_globals(self, deadline):
        from rc_policy_sdk import posix_shm
        for path, data in self.global_records():
            remaining(deadline)
            if data['anchor_id'] != self.anchor_id or data.get('anchor_epoch') != self.anchor_epoch:
                if data['anchor_id'] in self._ids({}, deadline):
                    raise BlockedInfrastructure('old global state anchor remains')
                path.unlink()
                continue
            # Caller has already proved every old worker/container has exited.
            try:
                posix_shm.unlink('/rcg' + data['store_id'])
            except posix_shm.MissingSegment:
                pass
            Path(data['lock_path']).unlink(missing_ok=True)
            path.unlink()

    def forget_global(self, identity):
        (self.state_dir / f'global-{identity}.json').unlink(missing_ok=True)

    def finish_global_namespace_cleanup(self, removed_anchors):
        for path, data in self.global_records():
            if data['anchor_id'] not in removed_anchors:
                raise BlockedCleanup('global state anchor removal unconfirmed')
            path.unlink()

    def snapshot(self):
        return dict(phase=self.phase, target=self.target, error=self.error,
                    cleanup_forced=self.cleanup_forced, run_id=self.run_id)
