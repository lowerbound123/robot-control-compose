"""Offline example inputs, services and policy fixtures."""
from pathlib import Path

import numpy as np
import pytest
from config_helpers import read_config
from rc_example_policy import ExamplePolicy
from rc_policy_sdk import PolicyCall, PolicyImages
from rc_policy_sdk.offline import LocalPolicyServices

ROOT=Path(__file__).resolve().parents[1]


EXAMPLE=ROOT/'policy/example'


@pytest.fixture
def example():return ExamplePolicy


@pytest.fixture
def config():return read_config(EXAMPLE/'policy.yaml.example')


@pytest.fixture
def images():
    return PolicyImages.from_arrays({name:np.full((2,3,3),value,np.uint8) for name,value in [('head',7),('left',19)]},
        timestamps={'head':12.5,'left':13.})


@pytest.fixture
def runtime():
    return PolicyCall('sample-42',5,9,3,'example-test')


def initialize(example, config, *, services=None):
    services=services or LocalPolicyServices(source_id='example',instance_id=config['id'],
        context_id='example-test',config_version=3,policy_root=EXAMPLE)
    policy=example();policy.initialize(config,services=services)
    return policy
