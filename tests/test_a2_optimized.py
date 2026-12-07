"""ACOne deployment metadata and source discovery."""
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / 'policy/a2_optimized'


def test_source_is_discoverable_and_uses_history_runtime(tmp_path):
    import json
    import shutil
    from robot_control.policy_catalog import discover
    from robot_control.yaml_config import load_yaml_config
    dest = tmp_path / 'policy' / SOURCE.name
    shutil.copytree(SOURCE, dest)
    shutil.copyfile(dest / 'policy.yaml.example', dest / 'policy.yaml')
    row, = discover(dest.parent)
    assert row['valid'] and row['id'] == 'a2_optimized'
    service = load_yaml_config(SOURCE / 'compose.yaml')['services']['policy']
    assert service['image'] == 'robot-control-compose-a2-optimized:local'
    modules = json.loads(service['environment']['RC_SOURCE_MODULES'])
    assert modules['rc_a2_optimized'] in service['environment']['PYTHONPATH']
    assert (SOURCE / service['build']['additional_contexts']['policy-deps'] / 'requirements.lock').is_file()
