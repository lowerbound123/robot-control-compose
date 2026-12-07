import hashlib
import json
from pathlib import Path
import shutil

import pytest

from rc_policy_sdk.bundle import load_bundle
from robot_control.config import PolicyRegistry, validate_entry
from robot_control.deployment_profile import DeploymentProfile, validate_host_bundle


ROOT = Path(__file__).resolve().parents[1]


def test_catalog_discovers_chain_without_host_implementations(tmp_path):
    from robot_control.image_catalog import catalog_component
    from robot_control.policy_catalog import discover

    components = {}
    for name in ('example', 'hold', 'example_chain'):
        directory = tmp_path / 'policy' / name
        directory.mkdir(parents=True)
        shutil.copyfile(ROOT / 'policy' / name / 'policy.yaml.example', directory / 'policy.yaml')
        if name == 'example_chain':
            continue
        shutil.copyfile(ROOT / 'policy' / name / 'bundle.json', directory / 'bundle.json')
        image = 'sha256:' + 'a' * 64
        (directory / 'compose.yaml').write_text(f'services:\n  policy:\n    image: "{image}"\n')
        components['policy/' + name] = dict(image_digest=image, files={
            path: hashlib.sha256((directory / path).read_bytes()).hexdigest() for path in ('bundle.json', 'compose.yaml')})
    index = tmp_path / 'release/image-catalog.json'
    index.parent.mkdir()
    index.write_text(json.dumps(dict(catalog_version=1, components=components)))

    directory = tmp_path / 'policy/example'
    assert catalog_component(directory, 'policy')['image_digest'] == image
    validate_entry(directory)
    assert DeploymentProfile.for_source(directory).mode == 'image'
    validate_host_bundle(directory, {'sdk_version': '0.19.0'})
    assert all(row['valid'] for row in discover(directory.parent))
    assert PolicyRegistry(directory.parent).get('example_chain').config['policies'] == ['example', 'example']
    with pytest.raises(ValueError, match='entry'):
        load_bundle(directory)

    (directory / 'compose.yaml').write_text('services: {}')
    with pytest.raises(ValueError, match='checksum'):
        validate_entry(directory)


def test_connector_prepare_freezes_device_config_using_image_catalog(tmp_path):
    from unittest.mock import Mock
    from robot_control.connector import ConnectorRobot
    from robot_control.image_catalog import catalog_component

    directory = tmp_path / 'connector/mock'
    (directory / 'devices').mkdir(parents=True)
    shutil.copyfile(ROOT / 'connector/mock/devices/default.yaml.example', directory / 'devices/default.yaml')
    compose = directory / 'compose.yaml'
    image = 'sha256:' + 'b' * 64
    compose.write_text(f'services:\n  connector:\n    image: "{image}"\n')
    index = tmp_path / 'release/image-catalog.json'
    index.parent.mkdir()
    index.write_text(json.dumps(dict(catalog_version=1, components={'connector/mock': {
        'image_digest': image, 'files': {'compose.yaml': hashlib.sha256(compose.read_bytes()).hexdigest()}}})))

    rc = {'robot': {'connector': 'body'}, 'connectors': {'body': {'source': 'mock', 'config': 'devices/default.yaml'}},
          'connector_directory': 'connector', 'frequency_hz': 30}
    proxy = ConnectorRobot(rc, tmp_path)
    proxy.runtime = Mock()
    proxy.prepare()
    proxy.runtime.prepare_connector_spec.assert_called_once()
    assert catalog_component(directory, 'connector')['image_digest'] == image
    index.unlink()
    with pytest.raises(ValueError, match='main.py'):
        proxy.prepare()
