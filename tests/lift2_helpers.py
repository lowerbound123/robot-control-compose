"""LIFT2 transport doubles for connector tests."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def lift2():
    spec = importlib.util.spec_from_file_location('tested_lift2', ROOT / 'connector/lift2/main.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def joint(offset=0):
    return NS(joint_pos=[offset+i for i in range(7)], joint_vel=[.1]*7,
              joint_cur=[.2]*7, mode=0)


def eef():
    return NS(x=.1, y=.2, z=.3, roll=.4, pitch=.5, yaw=.6, gripper=.7,
              quater_x=0., quater_y=0., quater_z=0., quater_w=1.,
              chx=0., chy=0., chz=0., vel_l=0., vel_r=0., height=0.,
              head_pit=0., head_yaw=0., tempFloatData=[0.]*6,
              tempIntData=[0]*6, mode1=0, mode2=0, timeCount=0)


class Publisher:
    def __init__(self):
        self.messages = []
        self.connections = 1
        self.error = None
        self.closed = False

    def get_num_connections(self): return self.connections
    def unregister(self): self.closed = True

    def publish(self, message):
        if self.error: raise RuntimeError(self.error)
        self.messages.append(message)


@pytest.fixture
def device(lift2, monkeypatch):
    pubs, subscriptions = {}, []

    def subscribe(topic, message_type, callback, **kwargs):
        subscriptions.append(topic)
        if 'joint_information' in topic: callback(joint(10 if topic.endswith('2') else 0))
        if 'pos_back' in topic: callback(eef())
        return NS(unregister=lambda: None)

    def publisher(topic, message_type, **kwargs):
        assert kwargs.get('queue_size') is None and not kwargs.get('latch', False)
        pubs[topic] = Publisher()
        return pubs[topic]

    ros = NS(init_node=lambda *a, **k: None, is_shutdown=lambda: False,
             Subscriber=subscribe, Publisher=publisher, signal_shutdown=lambda reason: None)
    binding = NS(rospy=ros, JointInformation=object, JointControl=lambda: joint(),
                 PosCmd=object, Image=object, CompressedImage=object)
    monkeypatch.setattr(lift2, '_load_ros', lambda: binding)
    robot = lift2.create_connector({'ros_master_uri': 'http://127.0.0.1:11311',
                                    'ros_ip': '127.0.0.1', 'connect_timeout_s': .1})
    robot.connect()
    yield robot, pubs, ros
    robot.close()
