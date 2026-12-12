"""OpenWAM protocol v2 and chunk boundaries through both production entry points."""
import base64
import json
from io import BytesIO

import numpy as np
import pytest
from openwam_helpers import CAMERAS, ROOT, SOURCES, frames, manifest, peer
from PIL import Image


@pytest.fixture(params=SOURCES)
def source(request):
    return request.param


def test_real_worker_releases_shared_images_and_keeps_socket_on_idle_reset(tmp_path, monkeypatch, source):
    import os
    from host_helpers import LocalPolicyProcess
    from worker_helpers import command_result
    from project_templates import copy_templates
    from rc_policy_sdk.images import ImagePool
    from worker_helpers import wait_until

    path = copy_templates(ROOT / 'policy' / source, tmp_path / source)
    roots = [ROOT / 'packages/policy-sdk/src', ROOT / 'policy' / source / 'src', ROOT / 'src']
    monkeypatch.setenv('PYTHONPATH', os.pathsep.join(map(str, roots)))
    with peer() as server:
        cfg = manifest(source)
        cfg['params']['service_url'] = server.url
        worker = LocalPolicyProcess(path, cfg, init_timeout_s=6, inference_timeout_s=4, release_timeout_s=4)
        pool = ImagePool(tmp_path / 'frames', cameras=CAMERAS)
        for name, frame in frames().items():
            pool.publish(name, frame, 1.)
        lease = pool.acquire()
        try:
            worker.start()
            connection, ping = server.messages.get(timeout=2)
            assert ping == {'type': 'ping'}
            def monitor(sequence):
                assert worker.supports_monitor and worker.submit_monitor(sequence)
                message = wait_until(worker.poll_monitor, 2)
                assert message['type'] == 'monitor_result', message
                return message['result']

            assert monitor(1)['protocol_version'] == 2
            for generation in (1, 2):
                if generation == 1:
                    server.replies.put('wait')
                worker.submit(dict(request_id=generation, generation=generation, config_version=generation,
                                   state={'qpos': [5.] * 14}, action_chunk=[], images=lease.descriptors,
                                   runtime=dict(control_epoch=generation, consumed_actions=0)))
                sender, obs = server.messages.get(timeout=2)
                if generation == 1:
                    try:
                        busy = monitor(2)
                        assert busy['inference_busy'] == busy['pending'] == 1 and worker.poll() is None
                        assert busy['model_stage'] == 'wait_response'
                    finally:
                        server.gate.set()
                result = wait_until(worker.poll, 4)
                assert result['type'] == 'result' and result['images_released'] is True, result
                actions = np.asarray(result['actions'])
                assert actions.shape == (32, 14)
                assert actions[1, 0] == (101 if generation == 1 else 1)
                ready = monitor(2 + generation)
                assert ready['pending'] == 0 and ready['last_request_bytes'] > 0
                np.testing.assert_array_equal(json.loads(ready['right_gripper_processed']), actions[:, 13])
                assert sender == connection and obs['type'] == 'chunk_obs'
                assert obs['prompt'] == (cfg['params']['task'] if generation == 1 else 'second task')
                worker.reset_context()
                if generation == 1:
                    worker.submit_command('task-change', 'switch-task', ['second task'])
                    patch = command_result(worker)['result']
                    assert patch == {'params.task': 'second task'}
                    worker.update_config(patch, 2)
        finally:
            forced = worker.close()
            assert worker.cleanup_confirmed and not worker.has_readers
            lease.release()
            pool.close()
        assert not forced and server.messages.empty()
