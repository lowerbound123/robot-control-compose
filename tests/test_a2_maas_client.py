"""RC and policy configuration save integration."""
import copy
from pathlib import Path
from types import SimpleNamespace
from rc_a2_maas.configuration import configure
from rc_a2_maas.runtime import RemotePolicy
from rc_policy_sdk.configuration import apply_candidate
from config_helpers import read_config

SOURCE = Path(__file__).resolve().parents[1] / 'policy/a2_maas'


def test_prepare_config_is_pure_and_save_uses_the_source_manifest(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SOURCE.parents[1] / "scripts"))
    import importlib.util
    import shutil
    from rc_policy_sdk.catalog import validate_policy
    from robot_control.yaml_config import render_yaml_config

    config = read_config(SOURCE / 'policy.yaml.example')
    validate_policy(config, 'a2_maas')
    session = SimpleNamespace(slot_count=32, slot_stride=15, calls=[])
    policy = RemotePolicy(config, session=session)

    for key, text, effect in [('params.robot_type', 'arx_lift2', 'reinitialize'),
                              ('params.service_url', 'ws://another:8765/v1/a2', 'reinitialize'),
                              ('params.task', "'new instruction'", 'reset'),
                              ('params.jpeg_quality', '91', 'reset'),
                              ('params.pipelined', 'true', None),
                              ('params.gripper_upper_value', '"+0.5"', None)]:
        proposal, effects = copy.deepcopy(config), []
        configure(policy, proposal, key, text, effects.append)
        assert proposal != config
        assert effects == ([effect] if effect else [])
        assert not session.calls
        apply_candidate(config, proposal)
    folder = tmp_path / 'policy/a2_maas'
    folder.mkdir(parents=True)
    template = folder / 'policy.yaml.example'
    shutil.copyfile(SOURCE / template.name, template)
    saved = folder / 'policy.yaml'
    saved.write_bytes(render_yaml_config(saved, config, template=template))
    assert read_config(saved) == config
    spec = importlib.util.spec_from_file_location('_a2_config_files', SOURCE.parents[1] / 'scripts/config_files.py')
    setup = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(setup)
    changes, documents = setup.configuration_updates(tmp_path)
    assert not changes and documents['policy/a2_maas/policy.yaml'] == config
    configure(policy, config, 'params.gripper_upper_value', 'auto', lambda _: None)
    assert 'gripper_upper_value' not in config['params']
