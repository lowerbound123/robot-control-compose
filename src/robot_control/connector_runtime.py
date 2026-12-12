"""Connector deployments share ownership/exit proofs, not policy lifecycle."""
import json
import os
from pathlib import Path
import uuid

from .config import atomic_json
from .runtime_spec import DeploymentSpec, map_host_path


class ConnectorRuntime:
    def prepare_connector_spec(self, identity, directory, config, cancel, deadline, *, debug_timing=False):
        anchor = self.check_infrastructure(deadline, cancel=cancel)
        directory = Path(directory)
        env = {key: value for key, value in os.environ.items() if key in
               ('PATH', 'HOME', 'LANG', 'DOCKER_HOST', 'DOCKER_CONTEXT', 'DOCKER_CERT_PATH', 'DOCKER_TLS_VERIFY')}
        env.update(RC_HOST_PROJECT_ROOT=self.context['host_root'], RC_UID=str(self.context['uid']), RC_GID=str(self.context['gid']))
        model = json.loads(self._run(['compose', '--project-directory', str(directory), '--env-file', '/dev/null',
            '-f', str(directory / 'compose.yaml'), 'config', '--format', 'json', '--no-path-resolution'],
            deadline, cwd=directory, env=env, cancel=cancel))
        if set(model.get('services', {})) != {'connector'}:
            raise ValueError('connector compose must contain one service named connector')
        self.check_external_networks(model, deadline, cancel)
        service = model['services']['connector']
        if service.get('depends_on') or service.get('privileged') or service.get('pid'):
            raise ValueError('connector cannot use sidecars, privileged mode or shared PID namespaces')
        from .deployment_profile import release_image
        image = release_image(directory.name, service['image'], kind='connector')
        image_id = json.loads(self._run(['image', 'inspect', image], deadline, cancel=cancel))[0]['Id']
        launch = uuid.uuid4().hex
        working = self.state_dir / ('connector-' + launch)
        working.mkdir(parents=True, mode=0o700)
        atomic_json(working / 'config.json', config)
        atomic_json(working / 'reader.json', {'container_id': getattr(self, 'rc_container_id', None)})
        endpoint = '/run/rc-connectors/c-' + launch[:20]
        source = '/workspace/connector/' + directory.name
        sdk = '/workspace/packages/connector-sdk/src'
        for key in ('build', 'profiles', 'container_name', 'pull_policy', 'healthcheck'): service.pop(key, None)
        service.update(image=image_id, ipc='container:' + anchor, restart='no', user=f"{self.context['uid']}:{self.context['gid']}")
        service['volumes'] = [
            {'type': 'volume', 'source': 'connector-rpc', 'target': '/run/rc-connectors'},
            {'type': 'bind', 'source': map_host_path(directory, directory, self.context), 'target': source, 'read_only': True},
            {'type': 'bind', 'source': str(Path(self.context['host_root']) / 'packages/connector-sdk/src'), 'target': sdk, 'read_only': True},
            {'type': 'bind', 'source': map_host_path(working, directory, self.context), 'target': '/runtime'},
        ]
        image_mode = bool(os.environ.get('RC_RELEASE_MANIFEST'))
        if image_mode:
            service['volumes'] = [mount for mount in service['volumes'] if mount['target'] not in (source, sdk)]
            service['entrypoint'] = []
        for mount in service['volumes']:
            if mount['type'] == 'bind': mount['bind'] = {'create_host_path': False}
        service['environment'] = dict(service.get('environment', {}), PYTHONPATH=sdk,
                                      HOME='/tmp', PYTHONPYCACHEPREFIX='/tmp/connector-pycache')
        if directory.name in ('mujoco', 'isaacsim'):
            if image_mode:
                raise ValueError('simulation connectors require a source deployment')
            common = '/workspace/packages/simulation-common/src'
            service['volumes'].append(dict(type='bind', source=self.context['host_root'] + '/packages/simulation-common/src',
                target=common, read_only=True, bind={'create_host_path': False}))
            env = service['environment']
            env['PYTHONPATH'] = common + ':' + sdk
            # Scene packs and the external UDS are under the read-only source mount.
            if directory.name == 'isaacsim' and config['simulation']['mode'] == 'managed':
                if config['simulation'].get('accept_eula') is not True:
                    raise ValueError('NVIDIA EULA acceptance required')
                env.update(ACCEPT_EULA='Y', NVIDIA_DRIVER_CAPABILITIES='all', RC_SIM_PYTHON='/isaac-sim/python.sh',
                           XDG_CACHE_HOME='/runtime/kit-cache', HOME='/runtime')
                env['PYTHONPATH'] += ':/opt/rc-kit'
                service['gpus'] = 'all'
        if image_mode:
            service['environment'].pop('PYTHONPATH', None)
            service['environment'].pop('RC_SOURCE_MODULES', None)
        service['command'] = ['python3', '-m', 'rc_connector_sdk', '--source', source + '/main.py',
            '--socket', endpoint, '--instance-id', identity, '--config-file', '/runtime/config.json', '--journal', '/runtime/pool.json']
        if debug_timing:
            service['command'].append('--debug-timing')
        model['volumes'] = {'connector-rpc': {'external': True, 'name': self.context['connector_rpc_volume']}}
        self._connector_generation = max(getattr(self, '_connector_generation', 0),
            max((h.generation for h in self.handles.values() if h.kind == 'connector'), default=0)) + 1
        frozen = DeploymentSpec(identity, str(directory), self._connector_generation, json.dumps(config), json.dumps(model), image_id,
            anchor, endpoint, self.anchor_epoch or '', 'connector', str(working / 'pool.json'))
        return frozen

    def start_connector(self, identity, directory, config, cancel, deadline, *, prepared=None):
        spec = prepared or self.prepare_connector_spec(identity, directory, config, cancel, deadline)
        return self.start(spec, spec.config_version, cancel, deadline)

    def connector_attempt(self, spec):
        return self.attempt_handle('connector:' + spec.policy_id, spec.config_version)

    def connector_ready(self, handle, info):
        if handle.kind != 'connector' or info['instance_id'] != handle.policy_id:
            raise RuntimeError('connector readiness identity mismatch')
        handle.host_instance_id = info['runtime_id']
        self._save(handle)
        reader = json.loads(Path(handle.connector_journal).with_name('reader.json').read_text())
        self.record_pool(info['pool_id'], reader_container_id=reader['container_id'])

    def record_connector_orphans(self):
        for handle in self.handles.values():
            if handle.kind != 'connector' or not handle.connector_journal: continue
            path = Path(handle.connector_journal)
            if not path.exists(): continue
            info = json.loads(path.read_text())
            if info['instance_id'] != handle.policy_id or (handle.host_instance_id and info['runtime_id'] != handle.host_instance_id):
                raise RuntimeError('connector pool journal identity mismatch')
            reader = json.loads(path.with_name('reader.json').read_text())
            self.record_pool(info['pool_id'], reader_container_id=reader['container_id'])
