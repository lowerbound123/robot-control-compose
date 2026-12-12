"""Test-owned host lifecycle; production never launches a local policy."""
import importlib.util
from contextlib import ExitStack
from pathlib import Path
import socket
import subprocess
import sys
import time
import shutil
import tempfile

from robot_control.process import PolicyProcess as RemotePolicyProcess
from source_helpers import write_fixture_bundle


def wait_for(callback, timeout=8):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        result = callback()
        if result: return result
        time.sleep(.01)
    raise AssertionError('host did not complete operation')


class Host:
    def __init__(self, root, identity=None, *, source_policy_id=None):
        identity = identity or next(p.parent.name for p in Path(root).glob('*/main.py'))
        for entry in Path(root).glob('*/main.py'):
            write_fixture_bundle(entry.parent)
        assert importlib.util.find_spec('rc_policy_sdk.host') is not None, 'policy host is missing'
        self.temp = tempfile.TemporaryDirectory(prefix='rch-', dir='/tmp')
        self.socket = str(Path(self.temp.name) / 'h.sock')
        self.log = open(Path(self.temp.name) / 'host.log', 'w+')
        source_args = ['--source-policy-id', source_policy_id] if source_policy_id is not None else []
        self.process = subprocess.Popen([sys.executable, '-m', 'rc_policy_sdk.host',
            '--socket', self.socket, '--policy-root', str(root), '--host-id', identity, *source_args],
            stdout=self.log, stderr=subprocess.STDOUT)
        def listening():
            if self.process.poll() is not None:
                return True
            try:
                with socket.socket(socket.AF_UNIX) as probe:
                    probe.settimeout(.1)
                    probe.connect(self.socket)
                return True
            except (FileNotFoundError, ConnectionRefusedError, TimeoutError):
                return False
        try:
            wait_for(listening)
            if self.process.poll() is not None:
                self.log.seek(0)
                raise AssertionError(self.log.read())
        except BaseException:
            self.close()
            raise

    def close(self):
        self.process.terminate()
        try: self.process.wait(10)
        except subprocess.TimeoutExpired:
            self.process.kill(); self.process.wait()
        self.log.close()
        self.temp.cleanup()


_hosts = {}


class LocalPolicyProcess(RemotePolicyProcess):
    def __init__(self, directory, config, version=1, *, python_command=None, **kwargs):
        identity = config.setdefault('id', 'test-policy')
        host_id = identity
        source_id = Path(directory).name
        host_key = (host_id, source_id)
        config.setdefault('schema_version', 3)
        execution = config.setdefault('execution', {})
        for key,value in dict(mode='sync',call_every_actions=1,control_mode='qpos').items():
            execution.setdefault(key,value)
        config.setdefault('params', {})
        if host_key not in _hosts:
            temporary = tempfile.TemporaryDirectory(prefix='rcp-', dir='/tmp')
            _hosts[host_key] = (temporary, None)
        temporary, host = _hosts[host_key]
        destination = Path(temporary.name) / source_id
        self.loaded_directory = destination
        shutil.copytree(directory, destination, dirs_exist_ok=True, ignore=shutil.ignore_patterns('__pycache__'))
        if host is None:
            host = Host(temporary.name, host_id, source_policy_id=source_id)
            _hosts[host_key] = (temporary, host)
        kwargs.pop('endpoint', None)
        kwargs.pop('exit_authority', None)
        super().__init__(directory, config, version, host_socket=host.socket, **kwargs)


def cleanup_hosts():
    from robot_control.host_client import HostClient
    # Finish every resource even if a disconnect or an earlier close fails.
    with ExitStack() as cleanup:
        for temporary, host in _hosts.values():
            cleanup.callback(temporary.cleanup)
            if host is not None:
                cleanup.callback(host.close)
        _hosts.clear()
        for client in list(HostClient._clients.values()):
            cleanup.callback(client.disconnect)
