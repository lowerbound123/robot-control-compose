"""ROS doubles and adapter state for connector tests."""
import threading
import time
from types import SimpleNamespace

import pytest


def wait_until(check, timeout=1):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.005)
    raise AssertionError("condition did not become true")


class ArmState:
    def __init__(self, offset=0):
        self.joint_pos = [offset + i for i in range(7)]
        self.joint_vel = [offset + i / 10 for i in range(7)]
        self.joint_cur = [offset + i / 100 for i in range(7)]
        self.end_pos = [offset + i / 1000 for i in range(6)]
        self.diagnostic = {"ready": True, "temperatures": [11, 12]}

    def get_fields_and_field_types(self):
        return dict.fromkeys(self.__dict__, "test")


class ArmCommand:
    def __init__(self):
        self.mode = 0
        self.joint_pos = [0.0] * 6
        self.end_pos = [0.0] * 6
        self.gripper = 0.0


class FakeContext:
    def __init__(self):
        self.running = False

    def ok(self):
        return self.running

    def try_shutdown(self):
        self.running = False


class FakeNode:
    def __init__(self):
        self.callbacks = {}
        self.published = {}
        self.destroyed = False

    def create_subscription(self, msg_type, topic, callback, qos):
        self.callbacks[topic] = callback
        return callback

    def create_publisher(self, msg_type, topic, qos):
        self.published[topic] = []
        return SimpleNamespace(publish=self.published[topic].append)

    def destroy_node(self):
        self.destroyed = True


class FakeExecutor:
    def __init__(self, context):
        self.context = context
        self.shutdown_called = False

    def add_node(self, node):
        self.node = node

    def spin_once(self, timeout_sec):
        time.sleep(min(timeout_sec, 0.005))

    def wake(self):
        pass

    def shutdown(self, timeout_sec):
        self.shutdown_called = True
        return True


@pytest.fixture
def fake_ros(monkeypatch):
    from connector_helpers import acone
    node = FakeNode()
    binding = SimpleNamespace(
        rclpy=SimpleNamespace(
            init=lambda **kwargs: setattr(kwargs["context"], "running", True),
            create_node=lambda *args, **kwargs: node,
        ),
        Context=FakeContext,
        Executor=FakeExecutor,
        message_type=ArmState,
        command_type=ArmCommand,
        CompressedImage=object,
        sensor_qos=object(),
        signal_options=0,
    )
    monkeypatch.setattr(acone, "_load_ros", lambda message_type: binding)
    return node


def connect_fake(robot, node):
    result = []
    thread = threading.Thread(target=lambda: _capture_connect(robot, result))
    thread.start()
    wait_until(lambda: "left" in node.callbacks and "right" in node.callbacks)
    node.callbacks["left"](ArmState(1))
    node.callbacks["right"](ArmState(10))
    thread.join(1)
    assert not thread.is_alive()
    assert result == [None]


def _capture_connect(robot, result, cancel_event=None):
    try:
        robot.connect(cancel_event=cancel_event)
        result.append(None)
    except Exception as error:
        result.append(error)


def robot_config(**patch):
    return {
        "feedback_left_topic": "left", "feedback_right_topic": "right",
        "command_left_topic": "command_left", "command_right_topic": "command_right",
        "camera_topics": {}, "connect_timeout_s": 0.6,
        **patch,
    }
