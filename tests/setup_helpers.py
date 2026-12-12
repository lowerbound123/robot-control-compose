"""Configuration setup, Compose rendering and synthetic policy directories."""
import importlib.util
import json
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def helpers():
    spec = importlib.util.spec_from_file_location('setup_config_files', ROOT / 'scripts/config_files.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def read_compose(path, *overlays):
    import os
    import subprocess
    if not shutil.which('docker'):
        pytest.skip('Docker CLI required for Compose config validation')
    env=dict(os.environ,RC_HOST_PROJECT_ROOT=str(ROOT),RC_HOST_POLICY_DIR=str(path.parent),
             RC_SDK_WHEELS=str(ROOT/'.setup/sdk-wheels'),RC_BASE_PROJECT='fixture',RC_UID='1000',RC_GID='1000',RC_DOCKER_GID='0',
             RC_DOCKER_SOCKET='/var/run/docker.sock',RC_RPC_VOLUME='fixture-rpc',RC_CONNECTOR_RPC_VOLUME='fixture-connectors',MODELS_DIR='/models',HF_CACHE_DIR='/cache')
    files = [arg for file in (path, *overlays) for arg in ('-f', str(file))]
    return json.loads(subprocess.check_output(['docker','compose','--env-file','/dev/null', *files,
        'config','--format','json','--no-path-resolution'],env=env))


def plugin(root, name='fifth-policy', **extra):
    folder = root / name
    folder.mkdir(parents=True)
    config = dict(schema_version=3, execution=dict(mode='sync', call_every_actions=1, control_mode='qpos'), params={}, **extra)
    (folder / 'policy.yaml').write_text(json.dumps(config))
    (folder / 'main.py').write_text('raise RuntimeError("discovery must not import")\ntype Modern = int\n')
    (folder / 'compose.yaml').write_text('services:\n  policy:\n    image: fixture:local\n')
    return folder
