"""ACOne's publication process and the ROS 2 transport it actually publishes to."""
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import pytest
from connector_control_helpers import results
from connector_helpers import ROOT, acone
from rc_connector_sdk.client import ConnectorClient


def test_command_connection_preflight_and_partial_publish(monkeypatch):
    from types import SimpleNamespace
    from robot_helpers import ArmCommand, FakeContext, FakeExecutor, FakeNode, robot_config

    node = FakeNode()
    calls = []
    matches = {'command_left': 1, 'command_right': 1}
    fail_right = False

    def publisher(message_type, topic, qos):
        def publish(message):
            calls.append(topic)
            if fail_right and topic == 'command_right':
                raise RuntimeError('injected right publisher failure')
        return SimpleNamespace(publish=publish, get_subscription_count=lambda: matches[topic])

    node.create_publisher = publisher
    bindings = SimpleNamespace(
        rclpy=SimpleNamespace(init=lambda **kw: setattr(kw['context'], 'running', True),
                              create_node=lambda *a, **kw: node),
        Context=FakeContext, Executor=FakeExecutor, command_type=ArmCommand, signal_options=0)
    monkeypatch.setattr(acone, '_load_ros', lambda *a, **kw: bindings)
    command = acone.create_split_connector(robot_config(), role='command', watermarks=None)
    events = []
    targets = {arm: {'mode': 'epos', 'values': [.01] * 7} for arm in ('left', 'right')}
    try:
        command.connect()
        command.set_command_observer(events.append)
        assert not node.callbacks
        matches['command_right'] = 0
        with pytest.raises(RuntimeError):
            command.execute_arms(targets)
        assert calls == [] and events == []
        matches['command_right'] = 1
        fail_right = True
        with pytest.raises(RuntimeError, match='right'):
            command.execute_arms(targets)
        assert calls == ['command_left', 'command_right']
        assert [event['arm'] for event in events] == ['left']
    finally:
        command.close()


def test_query_watermarks_invalidate_on_invalid_or_stale_arm():
    from rc_connector_sdk.command_process import FeedbackWatermarks
    from robot_helpers import ArmState, robot_config

    with tempfile.TemporaryFile() as file:
        shared = FeedbackWatermarks(file.fileno())
        file.truncate(shared.record.size)
        query = acone.create_split_connector(robot_config(feedback_timeout_s=.05),
                                              role='query', watermarks=shared)
        query._on_feedback('left', ArmState(1))
        assert shared.read() == {}
        query._on_feedback('right', ArmState(2))
        assert shared.read() == {'left': 1, 'right': 1}
        invalid = ArmState(3)
        invalid.joint_pos[3] = float('nan')
        query._on_feedback('left', invalid)
        query._on_feedback('right', ArmState(4))
        assert shared.read() == {}
        query._on_feedback('left', ArmState(5))
        assert shared.read() == {'left': 2, 'right': 2}
        time.sleep(.06)
        query._on_feedback('right', ArmState(6))
        assert shared.read() == {}


@pytest.mark.parametrize('lose_child', [False, True], ids=['drain', 'command-process-lost'])
def test_ros2_command_process_handshake_deliveries_and_exit(tmp_path, monkeypatch, lose_child):
    rclpy = pytest.importorskip('rclpy')
    messages = pytest.importorskip('robot_control_test_msgs.msg')
    from rclpy.qos import qos_profile_sensor_data

    namespace = '/acone_split_' + uuid.uuid4().hex[:10]
    monkeypatch.setenv('ROS_LOCALHOST_ONLY', '1')
    monkeypatch.setenv('ROS_DOMAIN_ID', '86')
    config = {'feedback_message_type': 'robot_control_test_msgs/msg/ArmState',
              'command_message_type': 'robot_control_test_msgs/msg/ArmCommand',
              'namespace': namespace, 'camera_topics': {}, 'connect_timeout_s': 12,
              'feedback_timeout_s': 5}
    sides = ('left', 'right')
    for arm in sides:
        for kind in ('feedback', 'command'):
            config[f'{kind}_{arm}_topic'] = f'{namespace}/{kind}/{arm}'
    rclpy.init()
    node = rclpy.create_node('test_peer', namespace=namespace)
    feedback = {arm: node.create_publisher(messages.ArmState, config[f'feedback_{arm}_topic'],
                                           qos_profile_sensor_data) for arm in sides}
    received = {arm: [] for arm in sides}

    def subscribe(arm):
        return node.create_subscription(messages.ArmCommand, config[f'command_{arm}_topic'],
                                        received[arm].append, 10)

    subscribe('left')
    endpoint = str(tmp_path / 'io')
    ready = Path(endpoint + '.ready')
    process = subprocess.Popen([sys.executable, '-m', 'rc_connector_sdk', '--source',
                                str(ROOT / 'connector/acone/main.py'), '--socket', endpoint,
                                '--config-json', json.dumps(config)])
    client = None
    sample = messages.ArmState()
    sample.joint_pos = [.01] * 7

    def spin_until(check):
        deadline = time.monotonic() + 8
        while not check():
            assert process.poll() is None and time.monotonic() < deadline
            for pub in feedback.values():
                pub.publish(sample)
            rclpy.spin_once(node, timeout_sec=.02)

    try:
        spin_until(lambda: all(p.get_subscription_count() for p in feedback.values())
                   and node.count_publishers(config['command_left_topic']) > 0)
        # Fresh feedback and just one command subscriber must not open either socket.
        until = time.monotonic() + .3
        spin_until(lambda: time.monotonic() >= until)
        assert not ready.exists()
        for suffix in ('.query', '.command'):
            with socket.socket(socket.AF_UNIX) as early, pytest.raises((ConnectionRefusedError, FileNotFoundError)):
                early.connect(endpoint + suffix)
        subscribe('right')
        spin_until(ready.exists)
        client = ConnectorClient(endpoint)
        state = client.get_state()['state']
        assert state['qpos'] == pytest.approx([.01] * 14)
        targets = {'left': {'mode': 'qpos', 'values': [.01, .02, .03, .04, .05, .06, -.7]},
                   'right': {'mode': 'epos', 'values': [-.01, -.02, -.03, -.04, -.05, -.06, -.9]}}
        identity = client.submit(targets, performance={'version': 1, 'points': []})
        receipt, = results(client, 1)
        assert receipt['id'] == identity and receipt['success']
        assert receipt['arms'] == {'left': 'published', 'right': 'published'}
        assert [(e['arm'], e['mode'], e['values7']) for e in receipt['events']] == [
            (arm, t['mode'], t['values']) for arm, t in targets.items()]
        assert all(receipt['feedback_watermarks'][s] >= state['sequences'][s] > 0 for s in sides)
        child_pid, = [p['pid'] for p in receipt['_performance']['points']
                      if p['stage'] == 'connector.driver_begin']
        assert child_pid != process.pid
        spin_until(lambda: all(received.values()))
        left, right = (received[arm][0] for arm in sides)
        assert (left.mode, right.mode) == (5, 4)
        assert list(left.joint_pos) == targets['left']['values'][:6]
        assert list(right.end_pos) == targets['right']['values'][:6]
        assert (left.gripper, right.gripper) == (-.7, -.9)
        if lose_child:
            os.kill(child_pid, signal.SIGKILL)
            assert process.wait(timeout=5) != 0
            with pytest.raises(RuntimeError, match='disconnected|closed'):
                client.submit(targets)
            assert [len(received[s]) for s in sides] == [1, 1]
        else:
            last = client.submit({'right': targets['right']})
            final = client.close(timeout=5)
            assert [(r['id'], r['success']) for r in final] == [(last, True)]
            assert process.wait(timeout=5) == 0
        assert not any(Path(endpoint + suff).exists() for suff in ('.query', '.command', '.ready'))
    finally:
        if client is not None:
            client.disconnect()
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=6)
        node.destroy_node()
        rclpy.shutdown()
