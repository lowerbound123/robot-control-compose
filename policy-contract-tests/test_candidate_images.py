"""Exercise digest-addressed internal artifacts with no network or checkout binds."""
import json
import os
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope='module')
def candidate():
    path = os.environ.get('RC_TEST_CANDIDATE')
    if not path:
        pytest.skip('set RC_TEST_CANDIDATE to a prepared core candidate manifest')
    import sys
    sys.path.insert(0, str(ROOT / 'scripts/release'))
    from upgrade import candidate_manifest
    manifest, images = candidate_manifest(Path(path))
    return Path(path).parent, {c['name']: c['version'] for c in manifest['components']}, images


def probe(image, code, *args, payload=None):
    subprocess.run(['docker', 'run', '--rm', '--pull', 'never', '--network', 'none', '-i',
                    '--entrypoint', 'python3', image, '-I', '-c', code, *args],
                   check=True, input=json.dumps(payload), text=True, timeout=45)


def test_installed_rc_sdks_anchor_and_mock(candidate):
    _, versions, images = candidate
    probe(images['robot-control'], """
import json, sys, sysconfig
from importlib.metadata import version
import robot_control.cli, rc_policy_sdk.events, rc_connector_sdk.wire
assert sysconfig.get_config_var('Py_GIL_DISABLED') == 1 and not sys._is_gil_enabled()
assert all(version(k) == v for k,v in json.load(sys.stdin).items())
""", payload={k: versions[k] for k in ('robot-control', 'rc-policy-sdk', 'rc-connector-sdk')})
    probe(images['ipc-anchor'], "import runpy; assert callable(runpy.run_path('/opt/robot-control/ipc-anchor.py')['run'])")
    probe(images['connector/mock'], """
import runpy, sys
from importlib.metadata import version
assert sys.version_info[:2] == (3, 10) and version('rc-connector-sdk') == sys.argv[1]
assert callable(runpy.run_path('/workspace/connector/mock/main.py')['create_connector'])
""", versions['rc-connector-sdk'])


@pytest.mark.parametrize('name', ['example', 'hold'])
def test_image_callbacks_without_overrides(candidate, name):
    from ruamel.yaml import YAML
    root, versions, images = candidate
    bundle = root / 'deployment' / 'policy' / name
    config = YAML(typ='safe').load((bundle / 'policy.yaml.example').read_text())
    target = json.loads((bundle / 'bundle.json').read_text())['image_policy_root']
    probe(images['policy/' + name], """
import json, sys
from pathlib import Path
from importlib.metadata import version
import numpy as np
from rc_policy_sdk.testing import FakePolicyRuntime, TestImages, load_entry
from rc_policy_sdk.runtime import invoke
target = Path(sys.argv[1])
assert version('rc-policy-sdk') == sys.argv[2]
mod = load_entry(target)
assert Path(mod.__file__).resolve() == target / 'main.py'
config, runtime, state = json.load(sys.stdin), FakePolicyRuntime(), {'qpos': list(range(14))}
context = None
try:
    context = invoke(mod.initialize, (config,), runtime)
    result = invoke(mod.policy, (context, state, [], TestImages(), config), runtime)
    assert len(result) > 0
    np.testing.assert_array_equal(result[0], state['qpos'])
    mod.reset_context(context)
finally:
    mod.release(context)
""", target, versions['rc-policy-sdk'], payload=config)
