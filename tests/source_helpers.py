"""Source-only fixtures for isolated Docker deployments."""
import json
import os
from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parents[1]


def smoke_evidence_directory(env_name, project):
    """Use the caller's evidence directory or keep output with this run's project ID."""
    directory = Path(os.environ.get(env_name, ROOT / 'dist' / 'verification' / project))
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def copy_runtime_sources(destination):
    # No configs, credentials, output files or host bytecode enter the fixture.
    for name in ('src', 'packages', 'docker', 'ros_ws/src/robot_control_test_sim'):
        shutil.copytree(ROOT / name, Path(destination) / name,
                        ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '*.egg-info', '.DS_Store'))
    copy_connectors(destination)


def copy_connectors(destination):
    from project_templates import copy_templates
    return copy_templates(ROOT / 'connector', Path(destination) / 'connector',
        ignore=lambda directory, names: {name for name in names if name != 'compose.yaml' and
                                         name.endswith(('.yaml', '.yml', '.json'))})


def configure_connector(config, directory, **values):
    from config_helpers import read_config
    config['connector_directory'] = '../connector'
    for spec in config['connectors'].values():
        spec['config'] = spec['config'].removesuffix('.example')
        path = Path(directory) / 'connector' / spec['source'] / spec['config']
        device = read_config(path)
        device.update(values)
        path.write_text(json.dumps(device))


def source_report():
    from rc_policy_sdk.source import validate_sources
    return validate_sources(json.loads(os.environ['RC_SOURCE_MODULES']))


def anchor_override(services):
    services['ipc-anchor'] = {'image': os.environ.get('RC_TEST_ANCHOR_IMAGE', 'robot-control-compose-anchor:local')}


def write_fixture_bundle(folder):
    """Create v2 metadata for synthetic class fixtures, without loading code."""
    folder = Path(folder)
    if (folder / 'bundle.json').exists():
        return
    (folder / 'tests').mkdir(exist_ok=True)
    (folder / 'tests' / 'contract_case.py').write_text('def build_case(): raise NotImplementedError\n')
    (folder / 'bundle.json').write_text(json.dumps({
        'bundle_version': 2, 'source_id': folder.name, 'policy_version': '0.1.0',
        'sdk_requirement': '>=0.20,<0.21', 'required_capabilities': [], 'entry_file': 'main.py',
        'entry_class': 'Policy', 'policy_api_version': 2,
        'image_policy_root': '/workspace/policy/' + folder.name, 'config_schema_version': 0,
        'migration_entry': None, 'contract_entry': 'tests/contract_case.py:build_case', 'assets': [],
    }))


def policy_case(source, *values):
    """Keep the machine identity independent of pytest display IDs."""
    import pytest
    return pytest.param(source, *values, marks=pytest.mark.policy_source(source))
