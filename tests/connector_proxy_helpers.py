"""Connector proxies with independent device settings."""
import json
from pathlib import Path

from config_helpers import read_config
from robot_control.connector import ConnectorRobot

ROOT = Path(__file__).resolve().parents[1]


def proxy(tmp_path):
    return ConnectorRobot({'connector_directory': str(ROOT / 'connector'),
        'connectors': {'body': {'source': 'mock', 'config': 'devices/default.yaml.example'}},
        'robot': {'connector': 'body'}}, tmp_path)


def safety_proxy(tmp_path, safety):
    device = tmp_path / 'device.yaml'
    device.write_text(json.dumps({'image_size': [12, 16], 'safety': safety}))
    config = read_config(ROOT / 'configs/rc.mock.yaml.example')
    config['safety'] = {'enabled': False, 'max_delta_per_step': [.2] * 14}
    config['connectors']['body']['config'] = str(device)
    return ConnectorRobot(config, ROOT), device
