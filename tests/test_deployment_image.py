"""Run against a locally built complete example image, with no repository mounts."""
import json
import os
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
from rc_policy_sdk.worker import _load_policy
p = PolicyHost('/', 'example-1', source_policy_id='example', policy_directory='/workspace/policy/example')
d = Path(p.preflight('example-1')['directory'])
m = _load_policy(d, 'check_example')
print(json.dumps([m._chunk_size(3), m.__file__, getattr(m, 'helper_file', None)]))
"""
    def load(*volumes):
        cmd = ['docker', 'run', '--rm', '--pull', 'never', '--network', 'none', '--entrypoint', 'python']
        for local, target in volumes:
            cmd += ['--mount', f'type=bind,source={local},target={target},readonly']
        return json.loads(subprocess.check_output([*cmd, image, '-c', code], text=True, timeout=30))

    assert load() == [3, directory + '/main.py', None]
    main = tmp_path / 'main.py'
    text = subprocess.check_output(['docker', 'run', '--rm', '--pull', 'never', '--network', 'none',
                                    '--entrypoint', 'cat', image, directory + '/main.py'], text=True, timeout=30)
    (tmp_path / 'override_helper.py').write_text('value = 11\n')
    main.write_text(text + '\nfrom . import override_helper\nhelper_file = override_helper.__file__\n'
                           'def _chunk_size(value): return override_helper.value\n')
    assert load((tmp_path, directory)) == [11, directory + '/main.py', directory + '/override_helper.py']
    main.write_text(text + '\ndef _chunk_size(value): return 29\n')
    assert load((main, directory + '/main.py')) == [29, directory + '/main.py', None]
    assert load() == [3, directory + '/main.py', None]
