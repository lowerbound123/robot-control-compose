"""Runtime device outages retain the policy across bounded connector recovery."""
import json
import time
from types import SimpleNamespace

import pytest

from robot_control.connector import ConnectorRobot
from project_templates import copy_templates
from test_controller import until
from test_example_controller import ROOT, command, example_rc


@pytest.mark.parametrize('limit,failures,mcp', [(3, 1, False), (2, 2, True), (0, 0, False)])
def test_feedback_loss_retries_only_connector(example_rc, monkeypatch, limit, failures, mcp):
    rc = example_rc
    old, worker = rc.robot.raw, rc._worker
    old.config.update(reconnect_attempts=limit, reconnect_interval_s=.05)
    if mcp:
        command(rc, 'take')
    else:
        command(rc, 'resume')
        until(lambda: rc.status()['consumed'] > 0)
    connect = ConnectorRobot.connect
    attempts = []

    def reconnect(robot, *args, **kwargs):
        attempts.append(robot)
        if len(attempts) <= failures:
            raise RuntimeError('robot still offline')
        return connect(robot, *args, **kwargs)

    monkeypatch.setattr(ConnectorRobot, 'connect', reconnect)
    get_state = old.client.get_state
    monkeypatch.setattr(old.client, 'get_state', lambda *a, **kw: {**get_state(*a, **kw), 'state_error': 'stale left arm feedback'})
    until(lambda: old.closed and rc._operation is None and
          (rc.connector_status()['retry_available'] or rc.robot.raw is not old), 6)
    assert rc._worker is worker and worker.runnable
    assert rc.control_owner == ('mcp' if mcp else 'policy')
    assert len(attempts) == min(failures + 1, limit)
    if failures == limit:
        assert not rc.connector_status()['connected']
        assert all(robot.closed for robot in attempts)
        cursor = rc.read_events()['next_seq']
        time.sleep(.2)
        assert not [e for e in rc.read_events(cursor)['events'] if e['level'] == 'error']
        assert len(attempts) == limit
        retry = rc.submit('connector retry', origin='mcp' if mcp else 'tui')
        assert rc.wait_operation(retry, 10)['status'] == 'succeeded'
    assert rc._worker is worker and rc.status()['state'] == 'paused'
    assert rc.connector_status()['connected'] and not rc.connector_status()['retry_available']
    assert rc.status()['queue_remaining'] == 0


def test_failed_first_publication_on_each_reconnect_shares_one_retry_budget(example_rc, monkeypatch):
    rc = example_rc
    worker = rc._worker
    rc.robot.raw.config.update(reconnect_attempts=2, reconnect_interval_s=.05)
    original = ConnectorRobot.poll_results
    failed_robots = set()

    def lost_publisher(robot):
        results = original(robot)
        for receipt in results:
            failed_robots.add(robot)
            receipt.update(success=False, error='ROS command subscriber disconnected')
        return results

    monkeypatch.setattr(ConnectorRobot, 'poll_results', lost_publisher)
    until(lambda: rc.connector_status()['retry_available'] and rc._operation is None, 8)
    assert len(failed_robots) == 3 and all(robot.closed for robot in failed_robots)
    assert rc._worker is worker and worker.runnable and not rc.connector_status()['connected']
    assert rc.connector_status()['reconnect_attempt'] == 2
    assert rc.buffer.consumed == 0


def test_clean_connector_exit_without_close_rpc_reconnects(example_rc):
    rc = example_rc
    old, worker = rc.robot.raw, rc._worker
    old.config.update(reconnect_attempts=1, reconnect_interval_s=.05)
    old.process.terminate()
    until(lambda: rc.robot.raw is not old and rc.connector_status()['phase'] == 'ready', 7)
    assert old.closed and old.process.returncode == 0
    assert rc._worker is worker and worker.runnable and rc.status()['state'] == 'paused'


def test_robot_restart_reanchors_hold_and_keeps_both_chain_workers(example_rc, monkeypatch):
    rc = example_rc
    copy_templates(ROOT / 'policy/example_chain', rc.registry.directory / 'example_chain')
    command(rc, 'policy switch example_chain')
    workers = rc._worker.member_workers()
    command(rc, 'resume')
    until(lambda: rc.status()['consumed'] > 0)
    old = rc.robot.raw
    old.config.update(reconnect_attempts=1, reconnect_interval_s=.05)
    new_pose = [.35] * 14
    device = {**old.config, 'initial_qpos': new_pose}
    old.config_path.write_text(json.dumps(device))
    get_state = old.client.get_state
    monkeypatch.setattr(old.client, 'get_state', lambda *a, **kw: {**get_state(*a, **kw), 'state_error': 'ROS stopped'})
    until(lambda: rc.robot.raw is not old and rc.connector_status()['phase'] == 'ready' and rc.robot.commands, 8)
    assert rc._worker.member_workers() == workers and all(w.runnable for w in workers.values())
    assert rc.status()['state'] == 'paused' and rc.status()['queue_remaining'] == 0
    assert all(list(target) == pytest.approx(new_pose) for target in rc.robot.commands)


@pytest.mark.parametrize('key,value', [('reconnect_attempts', -1), ('reconnect_attempts', True),
                                       ('reconnect_interval_s', 0), ('reconnect_interval_s', float('inf'))])
def test_invalid_reconnect_settings_fail_preflight(tmp_path, key, value):
    from test_connector_close_retry import proxy
    robot = proxy(tmp_path)
    robot.config_path = tmp_path / 'device.yaml'
    robot.config_path.write_text(f'{key}: {str(value).lower()}\n')
    with pytest.raises(ValueError, match=key):
        robot.prepare()


@pytest.mark.parametrize('change', [{'runtime_id': 'previous'}, {'pool_id': 'other'}, {'leases': ['unreleased']}])
def test_lost_close_rpc_requires_matching_empty_pool_receipt(tmp_path, change):
    from test_connector_close_retry import proxy
    robot = proxy(tmp_path)
    info = {'instance_id': 'body', 'runtime_id': 'active', 'pool_id': 'pool'}
    robot.client = SimpleNamespace(info=info, closed=True, disconnect=lambda **kwargs: None)
    robot.handle = SimpleNamespace(connector_journal=tmp_path / 'pool.json')
    forgotten = []
    robot.runtime = SimpleNamespace(stop_and_remove=lambda *args: SimpleNamespace(forced=False),
                                    forget_pool=forgotten.append)
    (tmp_path / 'pool.closed').write_text(json.dumps({**info, 'leases': [], **change}))
    with pytest.raises(RuntimeError, match='unconfirmed'):
        robot.close()
    assert not robot.closed and forgotten == []
