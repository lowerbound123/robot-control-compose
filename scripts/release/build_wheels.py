"""Build pure-Python distribution wheels from isolated, public package inputs."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
PROJECTS = {'robot-control': ROOT, 'policy-sdk': ROOT / 'packages/policy-sdk',
            'connector-sdk': ROOT / 'packages/connector-sdk'}


def build_wheels(output, *, projects=('policy-sdk',)):
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    wheels = []
    for name in projects:
        source = PROJECTS[name]
        wheel_index = ROOT / 'release/sdk-wheels.json'
        if not (source / 'pyproject.toml').exists() and wheel_index.is_file():
            prefix = {'policy-sdk': 'rc_policy_sdk-', 'connector-sdk': 'rc_connector_sdk-'}[name]
            items = json.loads(wheel_index.read_text())
            filename, = [f for f in items if f.startswith(prefix) and Path(f).name == f]
            shipped = ROOT / 'wheels' / filename
            if hashlib.sha256(shipped.read_bytes()).hexdigest() != items[filename]:
                raise ValueError(f'damaged SDK wheel: {filename}')
            shutil.copyfile(shipped, output / filename)
            wheels.append(output / filename)
            continue
        with tempfile.TemporaryDirectory() as tmp:
            staging = Path(tmp) / name
            package = {'robot-control': 'robot_control', 'policy-sdk': 'rc_policy_sdk',
                       'connector-sdk': 'rc_connector_sdk'}[name]
            for module in sorted((source / 'src' / package).rglob('*.py')):
                if module.is_symlink():
                    raise ValueError(f'symlink in wheel input: {module}')
                target = staging / module.relative_to(source)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(module, target)
            for path in [source / 'pyproject.toml', source / 'README.md', *source.glob('LICENSE*')]:
                if path.is_file():
                    shutil.copyfile(path, staging / path.name)
            wheel_dir = Path(tmp) / 'wheels'
            if shutil.which('uv'):
                command = ['uv', 'build', '--wheel', '--out-dir', str(wheel_dir), str(staging)]
            else:
                command = [sys.executable, '-m', 'pip', 'wheel', '--no-deps', '--ignore-requires-python',
                           '--wheel-dir', str(wheel_dir), str(staging)]
            subprocess.run(command, check=True)
            wheel, = wheel_dir.glob('*.whl')
            # os.replace within the output filesystem also works for concurrent setup processes.
            with tempfile.NamedTemporaryFile(dir=output, delete=False) as destination:
                with wheel.open('rb') as content:
                    shutil.copyfileobj(content, destination)
            os.replace(destination.name, output / wheel.name)
            wheels.append(output / wheel.name)
    return wheels


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--project', choices=PROJECTS, action='append')
    args = parser.parse_args()
    build_wheels(args.output, projects=args.project or tuple(PROJECTS))
