"""Local deployment and upgrade fixtures."""
import json

from robot_control.config import PolicyRecord
from robot_control.release_state import UpgradeTransaction


def bundle(folder):
    folder.mkdir()
    (folder / 'tests').mkdir()
    (folder / 'tests/contract_case.py').touch()
    (folder / 'main.py').write_text(
        'from rc_policy_sdk import BasePolicy\n'
        'class Policy(BasePolicy):\n'
        '    def step(self, state, action_chunk, images, *, call):\n'
        '        return self.make_result([state["qpos"]])\n')
    (folder / 'bundle.json').write_text(json.dumps(dict(bundle_version=2, source_id=folder.name, policy_version='1.0.0',
        sdk_requirement='==0.20.0', required_capabilities=['configure'], entry_file='main.py', entry_class='Policy', policy_api_version=2,
        image_policy_root='/opt/my-policy', config_schema_version=0, migration_entry=None,
        contract_entry='tests/contract_case.py:build_case', assets=[])))
    return PolicyRecord(folder, dict(id=folder.name))


def staged(root):
    config = root / 'policy' / 'demo' / 'policy.yaml'
    config.parent.mkdir(parents=True)
    config.write_bytes(b'old\n')
    return config, UpgradeTransaction(root / 'state')
