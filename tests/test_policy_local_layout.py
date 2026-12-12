"""Every model/LLM policy ships its own business sources and build inputs."""
import ast
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from robot_control.yaml_config import load_yaml_config

ROOT = Path(__file__).resolve().parents[1]
SOURCES = {
    path.parent.name: path.parent
    for path in (ROOT / 'policy').glob('*/policy.yaml.example')
    if load_yaml_config(path).get('kind') != 'chain'
}
MODULES = {name: next(p.name for p in (folder / 'src').glob('rc_*') if p.is_dir())
           for name, folder in SOURCES.items() if (folder / 'src').is_dir()}


def test_all_executable_sources_have_a_bundle():
    from rc_policy_sdk.bundle import load_bundle
    for source, directory in SOURCES.items():
        assert load_bundle(directory).source_id == source
        assert (directory / 'Dockerfile').is_file()
        assert (directory / 'compose.dev.yaml').is_file()



def test_only_public_sdks_remain_in_packages():
    assert {p.name for p in (ROOT/'packages').iterdir() if p.is_dir()} == {'policy-sdk','connector-sdk'}
    assert not (ROOT/'vendor/qwen35').exists()


@pytest.mark.parametrize('identity,module', MODULES.items())
def test_policy_owns_all_declared_sources_and_dependency_build_inputs(identity, module):
    folder = ROOT/'policy'/identity
    assert (folder/'src'/module/'__init__.py').is_file()
    assert (folder/'pyproject.toml').is_file()
    service = load_yaml_config(folder/'compose.yaml')['services']['policy']
    prefix = '/workspace/policy/'+identity
    origins = json.loads(service['environment']['RC_SOURCE_MODULES'])
    assert origins[module] == prefix+'/src'
    assert all(value.startswith(prefix+'/') for value in origins.values())
    assert all(value.startswith(prefix+'/') for value in service['environment']['PYTHONPATH'].split(':'))
    for mount in service.get('volumes', []):
        source = mount['source']
        if source.startswith('${RC_HOST_PROJECT_ROOT'):
            assert source.split('}',1)[1].startswith('/policy/'+identity+'/'),source
            assert mount['read_only'] is True
    build = service['build']
    assert (folder/build['context']/build['dockerfile']).resolve() == folder/'Dockerfile'
    for name, value in build.get('additional_contexts', {}).items():
        if name == 'sdk-wheels':
            assert 'RC_SDK_WHEELS' in value
        else:
            assert (folder/value).resolve().is_relative_to(folder)
    if identity.startswith('qwen35_'):
        assert origins['lerobot'] == prefix+'/vendor'
        assert (folder/'vendor/lerobot/__init__.py').is_file()
    for path in (folder/'src').rglob('*.py'):
        for node in ast.walk(ast.parse(path.read_text())):
            names = ([node.module] if isinstance(node,ast.ImportFrom) and node.level==0 and node.module
                     else [name.name for name in node.names] if isinstance(node,ast.Import) else [])
            for name in names:
                if name.startswith('rc_'):
                    assert name.split('.')[0] in (module,'rc_policy_sdk'),(path,name)


@pytest.mark.parametrize('identity,module', MODULES.items())
def test_entry_imports_with_only_its_own_source_tree_and_public_sdk(tmp_path, identity, module):
    source = ROOT/'policy'/identity
    assert (source/'src'/module).is_dir()
    folder = tmp_path/identity
    shutil.copytree(source/'src',folder/'src',ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
    for path in source.glob('*.py'):
        shutil.copyfile(path, folder/path.name)
    script = '''
import importlib, importlib.util, pathlib, sys
folder=pathlib.Path(sys.argv[1])
module_name=sys.argv[2]
from rc_policy_sdk.loader import load_policy_class
entry=load_policy_class(folder, 'isolated_entry')
module=importlib.import_module(module_name)
assert pathlib.Path(module.__file__).is_relative_to(folder/'src')
assert entry.API_VERSION == 2 and any(value is entry for value in vars(module).values())
assert not ({'rc_policy_sdk.worker', 'rc_policy_sdk.images', 'posix_ipc'} & sys.modules.keys())
assert not ({'torch','transformers','lerobot','rclpy','rospy'} & sys.modules.keys())
for name,loaded in tuple(sys.modules.items()):
    if name.startswith('rc_') and not name.startswith('rc_policy_sdk'):
        assert name.split('.')[0]==module_name,name
        assert pathlib.Path(loaded.__file__).is_relative_to(folder/'src'),loaded.__file__
'''
    env = dict(os.environ,PYTHONPATH=os.pathsep.join([str(folder/'src'),str(ROOT/'packages/policy-sdk/src')]))
    result = subprocess.run([sys.executable,'-c',script,str(folder),module],cwd=tmp_path,env=env,
                            text=True,capture_output=True)
    assert result.returncode==0,result.stderr


def test_copied_variants_have_distinct_modules_and_local_provider_helpers(monkeypatch):
    for identity in MODULES:
        monkeypatch.syspath_prepend(str(ROOT/'policy'/identity/'src'))
    from rc_qwen35_policy.runtime import AsyncQwenPolicy
    from rc_qwen35_twostage.runtime import AsyncQwenPolicy as TwoStagePolicy
    from rc_a2_optimized import A2OptimizedPolicy
    from rc_a2_optimized_lift2 import A2OptimizedLift2Policy
    from rc_llm_direction.provider_config import load_provider_config as direction_reader
    from rc_llm_failure.provider_config import load_provider_config as failure_reader
    assert AsyncQwenPolicy is not TwoStagePolicy and A2OptimizedPolicy is not A2OptimizedLift2Policy
    assert direction_reader is not failure_reader


@pytest.mark.parametrize('identity', ['qwen35_single', 'qwen35_twostage',
                                     'a2_optimized', 'a2_optimized_lift2'])
def test_owned_vendor_provenance_references_local_files(identity):
    vendor = ROOT / 'policy' / identity / 'vendor'
    manifest = json.loads((vendor / 'SOURCE_MANIFEST.json').read_text())
    records = manifest['files']
    files = records.keys() if isinstance(records, dict) else (record['file'] for record in records)
    for file in files:
        assert (vendor / file).is_file()
    for record in manifest.get('derived_files', []):
        path = ROOT / record['file']
        assert path.is_file() and path.is_relative_to(vendor.parent)


@pytest.mark.parametrize('identities', [pytest.param(('openwam_maas_acone', 'openwam_maas_lift2'), id='openwam-maas'),
                                     ('qwen35_single', 'qwen35_twostage'),
                                      ('a2_optimized', 'a2_optimized_lift2')])
def test_final_images_are_distinct_and_share_locked_dependencies(identities):
    left, right = [ROOT / 'policy' / identity for identity in identities]
    a, b = [load_yaml_config(folder / 'compose.yaml')['services']['policy'] for folder in (left, right)]
    assert a['image'] != b['image']
    assert a['build']['context'] == b['build']['context'] == '.'
    assert (left / 'dependencies/requirements.lock').read_bytes() == (right / 'dependencies/requirements.lock').read_bytes()



def test_policy_specific_scripts_and_documentation_are_owned():
    assert not (ROOT/'scripts/install_qwen35_patches.py').exists()
    assert not (ROOT/'scripts/migrate_llm_failure_prompts.py').exists()
    for identity in ('qwen35_single','qwen35_twostage'):
        assert (ROOT/'policy'/identity/'scripts/check_patches.py').is_file()
        assert (ROOT/'policy'/identity/'README.md').is_file()
    assert (ROOT/'policy/llm_failure/scripts/migrate_prompts.py').is_file()
    for name in ('pi05','internvla_maas','llm_direction','llm_failure','a2_optimized','a2_optimized_lift2'):
        assert (ROOT/'policy'/name/'README.md').is_file()


@pytest.mark.parametrize('identity,module', MODULES.items())
def test_scope_propagates_policy_owned_sources_to_worker_processes(monkeypatch, identity, module):
    spec=importlib.util.spec_from_file_location('local_layout_test_scope',ROOT/'scripts/test_scope.py')
    scope=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(scope)
    import subprocess
    from types import SimpleNamespace
    monkeypatch.setattr(subprocess, 'run', lambda *a, **kw: SimpleNamespace(returncode=0))
    calls=[]
    monkeypatch.setattr(sys,'argv',['test_scope.py','--policy',identity,'--collect-only'])
    monkeypatch.setattr(scope.os,'execve',lambda executable,args,env: calls.append(env))
    scope.main()
    assert str(ROOT/'policy'/identity/'src') in calls[0]['PYTHONPATH'].split(os.pathsep)


@pytest.mark.parametrize('selection', ['pi05', 'pi05_lift2', 'pi05,pi05_lift2'])
def test_shared_pi05_collection_respects_exact_sources(selection):
    target = 'tests/test_pi05_task_controls.py::test_task_command_validates_without_mutating_running_context'
    env = dict(os.environ, RC_TEST_POLICY_FILTER=selection, PYTEST_ADDOPTS='')
    result = subprocess.run([sys.executable, '-m', 'pytest', '-p', 'no:cacheprovider', '-q',
                             '--collect-only', target], cwd=ROOT, env=env, text=True,
                            capture_output=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert {line for line in result.stdout.splitlines() if line.startswith(target)} == {
        f'{target}[{source}]' for source in selection.split(',')}
