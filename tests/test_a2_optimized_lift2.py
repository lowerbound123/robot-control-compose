"""ACOne and LIFT2 share dependency inputs and keep distinct runtime payloads."""
from config_helpers import read_config
from history_helpers import ROOT

SOURCE = ROOT / 'policy/a2_optimized_lift2'


def test_lift2_is_discoverable_with_own_config_and_shared_a2_source(tmp_path):
    from project_templates import copy_templates
    from robot_control.config import PolicyRegistry

    copy_templates(SOURCE, tmp_path / SOURCE.name)
    registry = PolicyRegistry(tmp_path)
    record = registry.get(SOURCE.name)
    assert record.config['id'] == SOURCE.name and record.config['execution']['control_mode'] == 'qpos'
    params = record.config['params']
    assert [params['gripper_' + key] for key in ('upper_threshold', 'upper_value', 'lower_threshold', 'lower_value')] == [
        2.5, 4.9, 2.5, 0.]
    manifest = read_config(SOURCE / 'compose.yaml')['services']['policy']
    original = read_config(ROOT / 'policy/a2_optimized/compose.yaml')['services']['policy']
    assert manifest['image'] != original['image']
    assert manifest['build'] == original['build']
    assert 'rc_a2_optimized_lift2' in manifest['environment']['RC_SOURCE_MODULES']
    assert record.config['config_hints']['settings']['model_config.transition.trunk_mode']['choices'] == ['close', 'tail']
