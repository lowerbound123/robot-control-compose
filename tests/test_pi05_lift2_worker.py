"""Production LIFT2 Pi05 callbacks with real RC/worker and owned test inference."""
import json

import numpy as np
import pytest
from config_helpers import read_config
from controller_helpers import until
from example_helpers import command
from pi05_worker_helpers import ROOT, events, running as running
from project_templates import copy_templates

SOURCE = ROOT/'policy/pi05_lift2'

@pytest.mark.parametrize('mode', ['sync','async'])
def test_lift2_worker_hot_grippers_save_pause_and_resume(running, mode):
    rc, folder = running
    command(rc, f'policy pi05_lift2 config set execution.mode {mode}')
    command(rc, 'resume')
    until(lambda:rc.buffer.consumed>=4,5)
    worker = rc._worker
    np.testing.assert_allclose(rc.robot.commands[-1][[6,13]], [4.9,0.])
    for key,value,expected in [
        ('gripper_upper_threshold',3.,[0.,0.]),
        ('gripper_upper_value',4.,[0.,0.]),
        ('gripper_lower_threshold',2.,[2.5,0.]),
        ('gripper_lower_value',.25,[2.5,.25]),
        ('gripper_upper_threshold',2.5,[4.,.25]),
    ]:
        index = len(rc.robot.commands)
        command(rc, f'policy pi05_lift2 config set params.{key} {value}')
        def arrived():
            assert rc.status()['state'] != 'fault', rc.read_events()
            return any(np.allclose(row[[6,13]],expected) for row in rc.robot.commands[index:])
        until(arrived,5)
        assert rc._worker is worker and rc.status()['state']=='running'
    command(rc, 'policy pi05_lift2 config save')
    saved = read_config(folder/'policy.yaml')['params']
    assert [saved[key] for key in ('gripper_upper_threshold','gripper_upper_value','gripper_lower_threshold','gripper_lower_value')] == [2.5,4.,2.,.25]
    command(rc, 'pause')
    consumed = rc.buffer.consumed
    command(rc, 'resume')
    until(lambda:rc.buffer.consumed>consumed,5)
    assert rc._worker is worker and events(folder).count('load')==1


def test_lift2_runs_before_example_self_chain_and_releases_old_reader(running):
    rc, folder = running
    copy_templates(ROOT/'policy/example', folder.parent/'example')
    chain = folder.parent/'lift2_chain'
    chain.mkdir()
    (chain/'policy.yaml').write_text(json.dumps({'schema_version':3,'kind':'chain',
        'policies':['pi05_lift2','example','example']}))
    old = rc._worker
    command(rc, 'policy switch lift2_chain')
    assert old.cleanup_confirmed and not old.has_readers
    members = rc._worker.member_workers()
    assert set(members)=={'pi05_lift2','example-0','example-1'}
    assert len({worker.pid for worker in members.values()})==3
    command(rc, 'resume')
    until(lambda:rc.buffer.consumed>=4,5)
    command(rc, 'pause')
    np.testing.assert_allclose(rc.robot.commands[-1][[6,13]], [4.9,0.])
    assert all(worker.runnable for worker in members.values())
