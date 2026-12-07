"""Host launcher for isolated live Docker acceptance; no hardware or provider access."""
from config_helpers import read_config
from source_helpers import write_fixture_bundle
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import uuid

from source_helpers import (
    anchor_override, configure_connector, copy_runtime_sources, smoke_evidence_directory,
)

ROOT=Path(__file__).resolve().parents[1]
POLICY = '''
import sys,time
from pathlib import Path
from rc_policy_sdk import BasePolicy, PolicyCapabilities
type Number = float
class Policy(BasePolicy):
    capabilities = PolicyCapabilities(monitor=True)
    def initialize(self, config, *, services):
        super().initialize(config, services=services)
        self.delay = 0
        if config['params'].get('fail'): raise RuntimeError('injected initialize failure')
        self.frames, self.marker = 0, 0
        self.identity = config['id']
        self.source = str(Path(__file__).resolve().parent)
        self.delay = config['params'].get('release_delay', 0)
        self.external = Path('/external/marker').read_text()
    def step(self, state, action_chunk, images, *, call):
        assert all(not image.flags.writeable for image in images.values())
        self.frames += 1
        return self.make_result([state['qpos']])
    def close(self): time.sleep(getattr(self, 'delay', 0))
    def info(self):
        return {'frames': self.frames, 'marker': self.marker, 'identity': self.identity,
                'source': self.source, 'delay': self.delay, 'external': self.external,
                'python': list(sys.version_info[:2])}
    def mark(self, value): self.marker = value
    def monitor(self): return {'identity': self.identity, 'marker': self.marker}
'''


def main():
    token=uuid.uuid4().hex[:12]
    project = 'rc-dynamic-test-' + token
    evidence = smoke_evidence_directory('RC_DYNAMIC_EVIDENCE', project)
    directory=Path(tempfile.mkdtemp(prefix='rc dynamic '+token+' ')).resolve()
    copy_runtime_sources(directory)
    endpoint=json.loads(subprocess.check_output(['docker','context','inspect']))[0]['Endpoints']['docker']['Host'][7:]
    endpoint=str(Path(endpoint).resolve())
    for name in ('configs','.setup','outputs','snapshot','policy'):(directory/name).mkdir()
    external=directory.parent/('rc external '+token);external.mkdir();(external/'marker').write_text('shared')
    socket_gid = int(subprocess.check_output(['docker','run','--rm','--network','none','--entrypoint','stat',
        '--mount','type=bind,source='+endpoint+',target=/socket',
        os.environ.get('RC_TEST_WORKER314_IMAGE','robot-control-compose-policy:local'),'-c','%g','/socket'],text=True).strip())
    context=dict(version=3,deployment_id=token,host_root=str(directory),client_root='/workspace',base_project=project,
        rpc_volume=project+'-rpc',connector_rpc_volume=project+'-connector-rpc',uid=os.getuid(),gid=os.getgid(),docker_socket=endpoint,docker_gid=socket_gid)
    (directory/'.setup/runtime.json').write_text(json.dumps(context))
    config=read_config(ROOT/'configs/rc.mock.yaml.example')
    configure_connector(config, directory)
    config.update(startup_policy=None,frequency_hz=50)
    config['safety']['enabled']=False
    configure_connector(config, directory, initial_qpos=[0]*14, reset_qpos=[.25]*14)
    config['timeouts']=dict(initialize_s=20,inference_s=4,release_s=.2,shutdown_s=22)
    (directory/'configs/rc.mock.yaml').write_text(json.dumps(config))
    for name,params in [('a',{}),('b',{}),('c',{}),('failed',{'fail':True}),('slow',{'release_delay':40})]:
        folder=directory/'policy'/name;folder.mkdir()
        (folder/'main.py').write_text(POLICY)
        write_fixture_bundle(folder)
        (folder/'policy.yaml').write_text(json.dumps(dict(schema_version=3,execution=dict(mode='sync',call_every_actions=1,control_mode='qpos'),params=params,
            tui_commands={'info':dict(handler='info',args=[],help='context',timeout_s=2),
                          'mark':dict(handler='mark',args=['int'],help='mark this instance',timeout_s=2)})))
        (folder/'compose.yaml').write_text(json.dumps({'services':{'policy':{'image':os.environ.get('RC_TEST_WORKER314_IMAGE','robot-control-compose-policy:local'),
            'volumes':[{'type':'bind','source':str(external),'target':'/external','read_only':True}]}}}))
    for name,members in [('pair',['a','b','a']),('next',['b','c']),('partial',['a','a','failed'])]:
        folder=directory/'policy'/name;folder.mkdir()
        (folder/'policy.yaml').write_text(json.dumps(dict(schema_version=3,kind='chain',policies=members)))
    override={'services':{'robot-control':{'image':os.environ.get('RC_TEST_RC_IMAGE','robot-control-compose-dynamic-tests:local'),
        'command':['python3','/validation/container_dynamic_smoke.py'],
        'volumes':[{'type':'bind','source':str(ROOT/'tests'),'target':'/validation','read_only':True}]}}}
    anchor_override(override['services'])
    (directory/'override.json').write_text(json.dumps(override))
    env=dict(os.environ,RC_BASE_PROJECT=project,RC_UID=str(os.getuid()),RC_GID=str(os.getgid()),RC_RPC_VOLUME=context['rpc_volume'], RC_CONNECTOR_RPC_VOLUME=context['connector_rpc_volume'],
        RC_DOCKER_GID=str(context['docker_gid']),RC_DOCKER_SOCKET=endpoint,RC_MCP_PORT='0')
    compose=['docker','compose','--env-file','/dev/null','--project-directory',str(directory),'-p',project,
        '-f',str(ROOT/'compose.yaml'),'-f',str(directory/'override.json')]
    try:
        subprocess.run(compose+['up','-d','--no-build'],env=env,check=True)
        cid=subprocess.check_output(compose+['ps','-aq','robot-control'],env=env,text=True).strip()
        code=subprocess.check_output(['docker','wait',cid],timeout=240,text=True).strip()
        logs=subprocess.check_output(['docker','logs',cid],text=True,stderr=subprocess.STDOUT)
        (evidence/'container-smoke.log').write_text(logs)
        if (directory/'outputs/smoke.json').exists():shutil.copyfile(directory/'outputs/smoke.json',evidence/'container-smoke.json')
        data=read_config(directory/'outputs/smoke.json')
        assert code=='1' and len(data['outcomes'])==10,logs[-6000:]
        # Exercise the real public host down entry before the harness safety net.
        shutil.copyfile(ROOT/'compose.yaml',directory/'compose.yaml')
        (directory/'.env').write_text('')
        (directory/'.setup/base.env').write_text(''.join(key+"='"+value+"'\n" for key,value in env.items()
                                                      if key.startswith('RC_')))
        import sys
        sys.path.insert(0,str(ROOT/'scripts'))
        from compose_project import down
        status=down(directory,['-f',str(directory/'override.json'),'down','-v'])
        assert status==1, 'host down swallowed RC nonzero exit'
        data['host_down_exit_code']=status
        (evidence/'container-smoke.json').write_text(json.dumps(data,indent=2))
        print(logs[-6000:])
        print('public down exit code:',status)
    finally:
        # Exact task-owned project/deployment labels, never broad daemon pruning.
        ids=subprocess.check_output(['docker','ps','-aq','--filter','label=io.robot-control.deployment='+token],text=True).split()
        if ids:subprocess.run(['docker','rm','-f',*ids],check=True)
        ids=subprocess.check_output(['docker','ps','-aq','--filter','label=com.docker.compose.project='+project],text=True).split()
        if ids:subprocess.run(['docker','rm','-f',*ids],check=True)
        subprocess.run(compose+['down','-v','--remove-orphans'],env=env,check=True)
        for name in subprocess.check_output(['docker','network','ls','-q','--filter','label=com.docker.compose.project='+project],text=True).split():
            subprocess.run(['docker','network','rm',name],check=True)
    print('evidence:',evidence/'container-smoke.json')


if __name__=='__main__':main()
