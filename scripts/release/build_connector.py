#!/usr/bin/env python3
"""Build an optional complete ROS connector image without starting a driver."""
import argparse
from pathlib import Path
import tempfile
import uuid

from build_release import build, copy_file
from build_wheels import ROOT, build_wheels


def build_connector(name, tag):
    source = ROOT / 'connector' / name
    base = 'rc-connector-base:' + uuid.uuid4().hex[:12]
    options = ['--target', 'runtime']
    context = ROOT
    if name == 'acone':
        context = source
        options.extend(['--build-context', 'arx-msg=' + str(ROOT / 'ros_ws/src/arx5_arm_msg'),
                        '--build-context', 'test-msg=' + str(ROOT / 'ros_ws/src/robot_control_test_msgs')])
    build(base, context, source / 'Dockerfile', *options)
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        build_wheels(work / 'wheels', projects=('connector-sdk',))
        copy_file(source / 'main.py', work / 'connector/main.py')
        build(tag, work, ROOT / 'docker/connector.release.Dockerfile',
              '--build-context', 'connector-runtime=docker-image://' + base,
              '--build-arg', 'CONNECTOR_SOURCE=' + name)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', choices=('acone', 'lift2'))
    parser.add_argument('--tag', required=True)
    args = parser.parse_args()
    build_connector(args.source, args.tag)
