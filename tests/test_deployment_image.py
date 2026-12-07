"""Run against a locally built complete example image, with no repository mounts."""
import base64
import json
import os
from pathlib import PurePosixPath
import subprocess

import pytest


def test_image_loads_whole_partial_and_restored_source(tmp_path):
    image = os.environ.get('RC_TEST_EXAMPLE_IMAGE')
    if not image:
        pytest.skip('set RC_TEST_EXAMPLE_IMAGE to the prepared local example image ID')
    directory = '/workspace/policy/example'
    code = """
import json
from pathlib import Path
from rc_policy_sdk.host import PolicyHost
from rc_policy_sdk.loader import load_policy_class
p = PolicyHost('/', 'example-1', source_policy_id='example', policy_directory='/workspace/policy/example')
d = Path(p.preflight('example-1')['directory'])
cls = load_policy_class(d, 'check_example')
print(json.dumps([getattr(cls, 'source_marker', 3), str(d / 'main.py'), getattr(cls, 'helper_file', None)]))
"""
    def load(*volumes):
        cmd = ['docker', 'run', '--rm', '--pull', 'never', '--network', 'none', '--entrypoint', 'python']
        for local, target in volumes:
            cmd += ['--mount', f'type=bind,source={local},target={target},readonly']
        return json.loads(subprocess.check_output([*cmd, image, '-c', code], text=True, timeout=30))

    assert load() == [3, directory + '/main.py', None]
    # A full replacement must include the public class package and manifest,
    # taken from this image rather than importing a host repository package.
    snapshot = """
import base64, json
from pathlib import Path
root = Path('/workspace/policy/example')
print(json.dumps({str(path.relative_to(root)): base64.b64encode(path.read_bytes()).decode('ascii')
                  for path in root.rglob('*') if path.is_file() and (path.suffix == '.py' or path.name == 'bundle.json')}))
"""
    files = json.loads(subprocess.check_output(['docker', 'run', '--rm', '--pull', 'never', '--network', 'none',
        '--entrypoint', 'python', image, '-c', snapshot], text=True, timeout=30))
    for name, encoded in files.items():
        relative = PurePosixPath(name)
        assert not relative.is_absolute() and '..' not in relative.parts
        path = tmp_path.joinpath(*relative.parts)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(base64.b64decode(encoded))
    main = tmp_path / 'main.py'
    original = main.read_text()
    (tmp_path / 'override_helper.py').write_text('value = 11\n')
    main.write_text(original + '\nfrom . import override_helper\n'
        'class Policy(Policy):\n    source_marker = override_helper.value\n    helper_file = override_helper.__file__\n')
    assert load((tmp_path, directory)) == [11, directory + '/main.py', directory + '/override_helper.py']
    main.write_text(original + '\nclass Policy(Policy):\n    source_marker = 29\n')
    assert load((main, directory + '/main.py')) == [29, directory + '/main.py', None]
    assert load() == [3, directory + '/main.py', None]
