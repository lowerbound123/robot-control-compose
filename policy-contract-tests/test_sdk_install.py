from pathlib import Path
import os
import json
import shutil
import subprocess
import sys
from zipfile import ZipFile

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts/release'))
from build_wheels import build_wheels


@pytest.fixture(scope='module')
def sdk_wheels(tmp_path_factory):
    return build_wheels(tmp_path_factory.mktemp('sdk-wheels'), projects=('policy-sdk', 'connector-sdk'))


def test_isolated_sdk_wheels(tmp_path, sdk_wheels):
    wheels = sdk_wheels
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
assert version('rc-policy-sdk') == '0.20.0'
assert version('rc-connector-sdk') == '0.1.1'
for sdk in ('rc-policy-sdk', 'rc-connector-sdk'):
    runtime = [r for r in requires(sdk) if 'extra ==' not in r]
    assert len(runtime) == (1 if sdk == 'rc-policy-sdk' else 2)
    assert all(r.startswith(('numpy', 'posix-ipc')) for r in runtime)
    if sdk == 'rc-policy-sdk':
        assert runtime[0].startswith('numpy')
        assert any(r.startswith('posix-ipc') and 'host' in r for r in requires(sdk))
"""], cwd=tmp_path, env=env, check=True)


@pytest.mark.parametrize('source,package,public', [
    ('hold', 'rc_hold_policy', 'HoldPolicy'),
    ('example', 'rc_example_policy', 'ExamplePolicy'),
])
def test_core_source_wheel_supports_isolated_class_calls(tmp_path, sdk_wheels, source, package, public):
    """Exercise the installed source package as used by python -I image probes."""
    from build_release import copy_bundle
    from ruamel.yaml import YAML

    bundle = tmp_path / source
    copy_bundle(ROOT / 'policy' / source, bundle)
    output = tmp_path / 'source-wheels'
    env = {k: v for k, v in os.environ.items() if k not in ('PYTHONPATH', 'PYTHONHOME')}
    if shutil.which('uv'):
        build = ['uv', 'build', '--wheel', '--out-dir', str(output), str(bundle)]
    else:
        build = [sys.executable, '-m', 'pip', 'wheel', '--no-deps', '--wheel-dir', str(output), str(bundle)]
    subprocess.run(build, check=True, env=env, cwd=tmp_path)
    wheel, = output.glob('*.whl')
    installed = tmp_path / 'installed'
    subprocess.run([sys.executable, '-I', '-m', 'pip', 'install', '--no-index', '--no-deps',
                    '--target', str(installed), str(sdk_wheels[0]), str(wheel)],
                   check=True, env=env, cwd=tmp_path)
    config = YAML(typ='safe').load((bundle / 'policy.yaml.example').read_text())
    config['params']['chunk_size'] = 3
    if source == 'example':
        config['params'].update(table_logs=False, emit_events=False, reader_url='')
    subprocess.run([sys.executable, '-I', '-c', """
import importlib, json, pathlib, sys
installed, bundle, package, public = sys.argv[1:]
sys.path.insert(0, installed)
class NoHostImports:
    def find_spec(self, fullname, path=None, target=None):
        if (fullname.split('.')[0] in {'socket', 'posix_ipc', 'robot_control', 'rclpy', 'torch', 'transformers'}
                or fullname in {'rc_policy_sdk.worker', 'rc_policy_sdk.runtime', 'rc_policy_sdk.images'}):
            raise AssertionError('offline class imported host dependency: ' + fullname)
guard = NoHostImports()
sys.meta_path.insert(0, guard)
import numpy as np
from rc_policy_sdk import PolicyCall, PolicyImages
from rc_policy_sdk.loader import load_policy_class
from rc_policy_sdk.offline import LocalPolicyServices
cls = getattr(importlib.import_module(package), public)
assert load_policy_class(pathlib.Path(bundle)) is cls
assert pathlib.Path(importlib.import_module(package).__file__).is_relative_to(installed)
services = LocalPolicyServices(source_id=pathlib.Path(bundle).name, instance_id='isolated', policy_root=pathlib.Path(bundle))
policy = cls()
try:
    policy.initialize(json.load(sys.stdin), services=services)
    call = PolicyCall(observation_id='frame', consumed_actions=0, control_epoch=1,
                      config_version=1, context_id=services.identity.context_id)
    result = policy.step({'qpos': np.arange(14)}, [], PolicyImages.from_arrays({}), call=call)
    assert np.array_equal(result.chunk.actions, np.tile(np.arange(14), (3, 1)))
    assert result.control is None
finally:
    policy.close()
    services.close()
# The SDK test helper uses numpy.testing, whose assertion utilities may import
# socket indirectly; the guarded production class call above remains separate.
sys.meta_path.remove(guard)
from rc_policy_sdk.testing import run_contract
scratch = pathlib.Path(bundle).parent / 'contract-fixture'
scratch.mkdir()
run_contract(pathlib.Path(bundle), scratch)
assert not {'rc_policy_sdk.worker', 'rc_policy_sdk.runtime', 'rc_policy_sdk.images', 'posix_ipc'} & sys.modules.keys()
assert pathlib.Path(importlib.import_module(package).__file__).is_relative_to(installed)
""", str(installed), str(bundle), package, public], check=True, env=env, cwd=tmp_path,
                   input=json.dumps(config), text=True)
