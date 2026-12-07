from pathlib import Path
import os
import subprocess
import sys
from zipfile import ZipFile

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts/release'))
from build_wheels import build_wheels


def test_isolated_sdk_wheels(tmp_path):
    output = tmp_path / 'wheels'
    wheels = build_wheels(output, projects=('policy-sdk', 'connector-sdk'))
    with ZipFile(wheels[0]) as archive:
        notice, = [p for p in archive.namelist() if p.endswith('/LICENSE-transitions')]
        assert archive.read(notice) == (ROOT / 'packages/policy-sdk/LICENSE-transitions').read_bytes()
        assert not any('deploydev' in p for p in archive.namelist())
    env = {k: v for k, v in os.environ.items() if k not in ('PYTHONPATH', 'PYTHONHOME')}
    subprocess.run([sys.executable, '-m', 'venv', str(tmp_path / 'env')], check=True, env=env)
    python = str(tmp_path / 'env/bin/python')
    subprocess.run([python, '-I', '-m', 'pip', 'install', '--no-index', '--no-deps', *map(str, wheels)],
                   check=True, cwd=tmp_path, env=env)
    subprocess.run([python, '-I', '-c', """
from importlib.metadata import version, requires
import rc_policy_sdk.bundle, rc_connector_sdk.wire
assert version('rc-policy-sdk') == '0.19.0'
assert version('rc-connector-sdk') == '0.1.1'
for sdk in ('rc-policy-sdk', 'rc-connector-sdk'):
    runtime = [r for r in requires(sdk) if 'extra ==' not in r]
    assert len(runtime) == 2 and all(r.startswith(('numpy', 'posix-ipc')) for r in runtime)
"""], cwd=tmp_path, env=env, check=True)
