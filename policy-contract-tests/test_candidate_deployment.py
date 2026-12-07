"""Opt-in core candidate drills. Each test owns a fresh, loopback-only mock deployment."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import urllib.request
from contextlib import asynccontextmanager, contextmanager

import pytest


def candidate(variable):
    value = os.environ.get(variable)
    if not value:
        pytest.skip(f'set {variable} to an internal core manifest')
    path = Path(value).resolve(strict=True)
    data = json.loads(path.read_text())
    assert {c['name'] for c in data['components'] if c['name'].startswith('connector/')} == {'connector/mock'}
    return path, data


class MockDeployment:
    def __init__(self, directory):
        self.directory = directory
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            self.port = sock.getsockname()[1]
        self.url = f'http://127.0.0.1:{self.port}'
        self.env = dict(os.environ, RC_MCP_PORT=str(self.port), ROBOT_CONTROL_MCP_TOKEN='')

    def script(self, script, *args, check=True):
        return subprocess.run([sys.executable, str(script), *map(str, args)], cwd=self.directory,
                              env=self.env, check=check, text=True, timeout=300)

    def upgrade(self, manifest, action, *args, check=True):
        return self.script(manifest.parent / 'deployment/scripts/release/upgrade.py', action,
                            '--root', self.directory, '--candidate', manifest, *args, check=check)

    def active(self):
        return json.loads((self.directory / 'state/release-state.json').read_text())['release_id']

    def health(self):
        with urllib.request.urlopen(self.url + '/health', timeout=5) as response:
            return json.load(response)

    def members(self):
        setup = json.loads((self.directory / '.setup/runtime.json').read_text())
        ids = subprocess.check_output(['docker', 'ps', '-aq', '--filter',
            'label=io.robot-control.deployment=' + setup['deployment_id']], text=True).split()
        return json.loads(subprocess.check_output(['docker', 'inspect', *ids])) if ids else []

    @asynccontextmanager
    async def client(self):
        import httpx2
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client
        async with httpx2.AsyncClient(trust_env=False) as http:
            async with streamable_http_client(self.url + '/mcp', http_client=http) as streams:
                async with ClientSession(*streams[:2]) as session:
                    await session.initialize()
                    yield session


@contextmanager
def installed(tmp_path, manifest):
    if os.getuid() == 0:
        pytest.skip('setup requires a non-root user with local Docker access')
    directory = tmp_path / 'mock-deployment'
    shutil.copytree(manifest.parent / 'deployment', directory)
    demo = MockDeployment(directory)
    demo.script(directory / 'scripts/setup_project.py', '--config-only')
    assert not list((directory / 'policy').rglob('*.py'))
    assert not list((directory / 'connector').rglob('*.py'))
    try:
        demo.upgrade(manifest, '--apply')
        health = demo.health()
        assert health['state'] == 'paused' and health['policy'] == 'hold'
        yield demo
    finally:
        demo.script(directory / 'scripts/compose_project.py', 'down', '--remove-orphans')
        assert not demo.members()
        setup = json.loads((directory / '.setup/runtime.json').read_text())
        assert not subprocess.check_output(['docker','ps','-aq','--filter',
            'label=com.docker.compose.project=' + setup['base_project']]).strip()
        assert not list((directory / 'outputs/recovery').glob('*.json'))
        records = [json.loads(p.read_text()) for p in (directory / 'outputs/runtime').glob('rcp-*.json')]
        assert all(r['phase'] == 'removed' and not r['uncertain'] and not r['cleanup_forced'] for r in records)
        assert not list((directory / 'outputs/runtime').glob('pool-*.json'))


async def call(session, name, **arguments):
    reply = await session.call_tool(name, dict(wait=True, **arguments))
    assert not reply.is_error, reply.content
    receipt = reply.structured_content
    assert receipt['status'] == 'succeeded', receipt
    return receipt.get('result')


def test_example_self_chain(tmp_path):
    manifest, metadata = candidate('RC_TEST_CANDIDATE')

    async def exercise(demo):
        async with demo.client() as session:
            await call(session, 'take')
            await call(session, 'policy_chain', policies=['example', 'example'], timeout_s=60)
            contexts = {}
            for instance in ('example-0', 'example-1'):
                result = await call(session, 'policy_command', instance_id=instance, command='example')
                assert result['instance'] == instance
                contexts[instance] = result['context_id']
            assert len(set(contexts.values())) == 2
            workers = {}
            for container in demo.members():
                instance = container['Config']['Labels'].get('io.robot-control.policy')
                if instance:
                    output = subprocess.check_output(['docker', 'top', container['Id'], '-eo', 'pid,args'], text=True)
                    worker, = [r for r in output.splitlines() if 'rc_policy_sdk.host_runtime' in r]
                    workers[instance] = (container['Id'], worker.split()[0])
            assert set(workers) == contexts.keys() and len(set(workers.values())) == 2
            print(json.dumps(dict(contexts=contexts, workers=workers)))

    with installed(tmp_path, manifest) as demo:
        assert demo.active() == metadata['release_id']
        asyncio.run(exercise(demo))


def test_mock_publication_lease_and_exit(tmp_path):
    manifest, _ = candidate('RC_TEST_CANDIDATE')

    async def exercise(demo):
        async with demo.client() as session:
            await call(session, 'take')
            await call(session, 'policy_chain', policies=['example', 'example'], timeout_s=60)
            await call(session, 'return')
            for _ in range(100):
                consumed = demo.health()['consumed']
                if consumed:
                    break
                await asyncio.sleep(.1)
            assert consumed > 0
            await call(session, 'take')
            result = await call(session, 'policy_command', instance_id='example-0', command='example')
            images = json.loads(result['images'])
            assert result['calls'] and images and all(v['readonly'] for v in images.values())
            print('confirmed actions', consumed, 'read-only cameras', sorted(images))

    with installed(tmp_path, manifest) as demo:
        asyncio.run(exercise(demo))


def test_failed_upgrade_restores_previous_release(tmp_path):
    from ruamel.yaml import YAML
    old_manifest, previous = candidate('RC_TEST_PREVIOUS_CANDIDATE')
    new_manifest, target = candidate('RC_TEST_CANDIDATE')
    assert previous['release_id'] != target['release_id']
    with installed(tmp_path, old_manifest) as demo:
        config = demo.directory / 'configs/rc.mock.yaml'
        original = config.read_bytes()
        yaml = YAML()
        bad = yaml.load(original)
        bad['startup_policy'] = 'missing_for_rollback_drill'
        fixture = tmp_path / 'candidate.yaml'
        with fixture.open('w') as out:
            yaml.dump(bad, out)
        change = ('--config', '@rc:rc.mock.yaml=' + str(fixture))
        demo.upgrade(new_manifest, '--plan', *change)
        assert config.read_bytes() == original and demo.active() == previous['release_id']
        assert demo.upgrade(new_manifest, '--apply', *change, check=False).returncode != 0
        journals = [json.loads(p.read_text()) for p in (demo.directory / 'state/upgrades').glob('*/journal.json')]
        assert any(j['stage'] == 'ROLLED_BACK' and j['release_id'] == target['release_id'] for j in journals)
        assert not (demo.directory / 'state/pending.json').exists()
        assert config.read_bytes() == original and demo.active() == previous['release_id']
        assert demo.health()['state'] == 'paused'
        demo.upgrade(new_manifest, '--apply')
        assert demo.active() == target['release_id'] and demo.health()['policy'] == 'hold'
        print('restored then upgraded', previous['release_id'], target['release_id'],
              'config SHA-256', hashlib.sha256(original).hexdigest())
