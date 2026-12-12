import csv
import json
import time
from pathlib import Path

import pytest
from controller_helpers import ready, until
from recording_helpers import operation


@pytest.mark.parametrize('hz', [1, 30, 100])
def test_recording_is_independent_of_control_and_pause_and_mcp(setup_controller,hz):
    controller, robot, _ = setup_controller
    controller.config['frequency_hz']=hz
    worker=ready(controller)
    generation=controller.buffer.generation
    status=operation(controller,'record start')
    assert status['state']=='recording'
    assert controller._worker is worker and controller.buffer.generation==generation
    until(lambda:controller.status()['recording']['samples_written']>=8,5)
    operation(controller,'take')
    until(lambda:controller.status()['recording']['samples_written']>=12,5)
    status=operation(controller,'record stop')
    assert controller.control_owner=='mcp'
    with (Path(status['path'])/'qpos.csv').open() as f: rows=list(csv.reader(f))
    assert len(rows)>=13
    assert controller.query('status')['recording']['state']=='idle'


def test_inference_images_and_config_and_send_events_are_saved(setup_controller):
    controller,robot,_=setup_controller
    worker=ready(controller)
    operation(controller,'record start')
    operation(controller,'resume')
    until(lambda:worker.requests)
    worker.finish([[.1]*14])
    until(lambda:controller.buffer.consumed>0)
    status=operation(controller,'record stop')
    folder=Path(status['path'])
    policy=[json.loads(x) for x in (folder/'policy.jsonl').read_text().splitlines()]
    observation=next(x for x in policy if x['event']=='policy.observation')
    assert set(observation['image_files'])=={'head','left_wrist','right_wrist'}
    assert all((folder/f['file']).is_file() for f in observation['image_files'].values())
    controls=[json.loads(x) for x in (folder/'control.jsonl').read_text().splitlines()]
    assert any(x['event']=='control.published' for x in controls)
    assert any(x['event']=='control.attempt' for x in controls)
    assert (folder/'configs/initial.json').is_file()


def test_recording_keeps_session_across_switch_and_preserves_config_history(setup_controller):
    controller, _, _ = setup_controller
    ready(controller)
    first = operation(controller, 'record start')
    operation(controller, 'policy first config set params.value 7')
    operation(controller, 'policy switch second')
    assert controller.status()['recording']['session_id'] == first['session_id']
    operation(controller, 'global set record_marker 42')
    until(lambda:controller._record_global_version == controller._global_service.version)
    status = operation(controller, 'record stop')
    configs = [json.loads(path.read_text()) for path in (Path(status['path'])/'configs').glob('*.json')]
    snapshots = [data for data in configs if 'instances' in data]
    assert any(data['instances'][0]['config']['params']['value'] == 1 for data in snapshots)
    assert any(data['instances'][0]['config']['params']['value'] == 7 for data in snapshots)
    assert any(data['instances'][0]['instance_id'] == 'second' for data in snapshots)
    assert any(data.get('kind') == 'globals' and data['value'].get('record_marker') == 42 for data in configs)


def test_recording_mcp_mixed_modes_and_sync_inference_wait(setup_controller):
    from robot_control.direct_commands import structured_step
    controller, _, _ = setup_controller
    worker = ready(controller)
    operation(controller, 'record start')
    operation(controller, 'resume')
    until(lambda: len(worker.requests) == 1)
    before = controller.status()['recording']['samples_written']
    until(lambda:controller.status()['recording']['samples_written'] >= before + 4)
    operation(controller, 'take')
    identity = controller.submit_direct([structured_step(4,
        {'left': {'end_pos':[.01,0,0,0,0,0], 'gripper':-3.4}}, 'fast')])
    assert controller.wait_operation(identity, 3)['status'] == 'succeeded'
    after = controller.status()['recording']['samples_written']
    until(lambda:controller.status()['recording']['samples_written'] >= after + 3)
    status = operation(controller, 'record stop')
    assert controller.control_owner == 'mcp' and controller.buffer.consumed == 0
    rows = {}
    for mode in ('epos','qpos'):
        with (Path(status['path'])/f'control_{mode}.csv').open() as stream:
            rows[mode] = list(csv.reader(stream))[1:]
    assert any(row[3:10] == ['']*7 and row[10:] == ['']*7 for row in rows['epos'])
    assert any(any(left[3:10]) and left[10:] == ['']*7
               and right[3:10] == ['']*7 and any(right[10:])
               for left, right in zip(rows['epos'], rows['qpos']))
    # Closing recording never waits for the outstanding policy inference.
    assert controller.status()['in_flight'] is True


def test_record_help_status_and_invalid_arguments_do_not_change_generation(setup_controller):
    from robot_control.help_document import help_text
    controller, _, _ = setup_controller
    ready(controller)
    generation = controller.buffer.generation
    help_result = operation(controller, 'help')
    assert 'record' in help_result['help']
    assert help_result['help'] == help_text(help_result['help_document'])
    assert operation(controller, 'record status')['state'] == 'idle'
    for line in ('record invalid', 'record start extra', 'record on', 'record off', 'record toggle'):
        with pytest.raises(ValueError):
            controller.submit(line)
    assert controller.buffer.generation == generation


def test_inference_records_actual_leased_frame_when_image_pool_is_full(setup_controller, monkeypatch):
    import numpy as np
    from rc_policy_sdk.images import map_images
    from robot_control.connector import ImagesPending
    controller, robot, _ = setup_controller
    ready(controller)
    leases = []
    try:
        with controller._lock:
            for number in (1, 2, 3):
                pixels = np.full((12, 16, 3), number, np.uint8)
                pixels.flags.writeable = False
                monkeypatch.setattr(robot, 'read_images', lambda pixels=pixels, number=number:
                    {camera: (pixels, float(number)) for camera in ('head', 'left_wrist', 'right_wrist')})
                _, lease, _ = controller._snapshot()
                leases.append(lease)
        # The three pinned frames are setup. Only the post-release observation
        # should enter the recorder's bounded image queue.
        operation(controller, 'record start')
        with controller._lock:
            newer = np.full((12, 16, 3), 99, np.uint8)
            newer.flags.writeable = False
            monkeypatch.setattr(robot, 'read_images', lambda:
                {camera: (newer, 99.) for camera in ('head', 'left_wrist', 'right_wrist')})
            with pytest.raises(ImagesPending):
                controller._snapshot()
            assert controller._observation_serial == 3
            leases[0].release()
            _, lease, runtime = controller._snapshot()
            leases.append(lease)
            with map_images(leases[2].descriptors) as images:
                assert int(images['head'][0,0,0]) == 3
            with map_images(lease.descriptors) as images:
                expected = images['head'].copy()
            assert int(expected[0,0,0]) == 99
            before = [slot['leases'] for slots in controller._pool._slots.values() for slot in slots]
        status = operation(controller, 'record stop')
        policy = [json.loads(row) for row in (Path(status['path'])/'policy.jsonl').read_text().splitlines()]
        observation, = [row for row in policy if row.get('event') == 'policy.observation']
        assert observation['observation_id'] == runtime['observation_id']
        frame = observation['image_files']['head']
        from robot_control.recording_media import read_rgb
        rgb, size = read_rgb(Path(status['path']), frame)
        np.testing.assert_array_equal(np.frombuffer(rgb,np.uint8).reshape(size[1],size[0],3), expected)
        assert frame['timestamp'] == 99.0
        assert before == [slot['leases'] for slots in controller._pool._slots.values() for slot in slots]
    finally:
        for lease in leases:
            lease.release()
