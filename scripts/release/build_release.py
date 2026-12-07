#!/usr/bin/env python3
"""Build the internal core candidate in a new directory. Never push or tag upstream."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from email.parser import BytesParser
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import uuid
from zipfile import ZipFile

from build_wheels import ROOT, build_wheels

CORE = ('example', 'hold', 'example_chain')
BUNDLE_FILES = {'main.py', 'bundle.json', 'compose.yaml', 'compose.dev.yaml',
                '.dockerignore', 'Dockerfile', 'Dockerfile.dockerignore', 'SOURCE_MANIFEST.json',
                'README.md', 'LICENSE.md', 'pyproject.toml', 'requirements.lock',
                'build-requirements.in', 'build-requirements.lock'}


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def copy_file(source, target):
    if source.is_symlink():
        raise ValueError(f'symlink is not a release input: {source}')
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)


def copy_bundle(source, destination):
    # Deliberate allowlist for the three core sources, including local tests.
    for path in sorted(source.rglob('*')):
        relative = path.relative_to(source)
        if path.is_symlink():
            raise ValueError(f'symlink is not a release input: {path}')
        if not path.is_file() or '__pycache__' in relative.parts or '.local.' in path.name:
            continue
        if ((len(relative.parts) == 1 and (path.name in BUNDLE_FILES or path.name == 'policy.yaml.example'))
                or (relative.parts[0] in ('tests', 'src') and path.suffix == '.py')):
            copy_file(path, destination / relative)


def capture(command):
    return subprocess.check_output(command, cwd=ROOT, text=True).strip()


def build(tag, context, dockerfile, *options):
    subprocess.run(['docker', 'build', '--tag', tag, '--file', str(dockerfile),
                    *options, str(context)], check=True)


def assemble(output, work):
    deploy = output / 'deployment'
    for name in CORE:
        source = ROOT / 'policy' / name
        copy_bundle(source, output / 'bundles' / name)
        copy_file(source / 'policy.yaml.example', deploy / 'policy' / name / 'policy.yaml.example')
        copy_file(source / 'LICENSE.md', deploy / 'policy' / name / 'LICENSE.md')
        if (source / 'bundle.json').exists():
            copy_file(source / 'bundle.json', deploy / 'policy' / name / 'bundle.json')
            # Operator-selected code and saved configuration have independent locations.
            overlay = (source / 'compose.dev.yaml').read_text().replace(
                '${RC_HOST_POLICY_DIR:?Run setup.sh first}', '${RC_RELEASE_DEV_DIR:?Set the absolute development bundle path}')
            (deploy / 'policy' / name / 'compose.dev.yaml').write_text(overlay)
    mock = output / 'connector-bundles/mock'
    for name in ('main.py', 'requirements.lock', 'devices/default.yaml.example'):
        copy_file(ROOT / 'connector/mock' / name, mock / name)
    copy_file(ROOT / 'connector/mock/Dockerfile.release', mock / 'Dockerfile')
    (mock / 'compose.yaml').write_text('services:\n  connector:\n    image: robot-control-compose-mock-connector:local\n'
        '    build:\n      context: .\n      additional_contexts:\n        sdk-wheels: ${RC_SDK_WHEELS:?Set SDK wheel directory}\n')
    for path in ('compose.release.yaml', 'compose.yaml', '.env.example', 'setup.sh', 'rc.yaml.example',
                 'configs/rc.mock.yaml.example', 'configs/global.env.example', 'configs/robots/mock.yaml.example',
                 'connector/mock/devices/default.yaml.example',
                 'requirements/setup.lock', 'licenses/manifest.json', 'licenses/policy-sources.md',
                 'release/manifest.schema.json', 'release/support-matrix.yaml'):
        copy_file(ROOT / path, deploy / path)
    runtime_tools = ('setup_project.py', 'config_files.py', 'config_validation.py', 'policy_setup.py',
                     'policy_migrations.py', 'compose_project.py', 'compose_shortcuts.py', 'compose.sh',
                     'up.sh', 'down.sh', 'attach.sh', 'build.sh', 'verify_recording.py',
                     'release/upgrade.py', 'release/upgrade_sources.py', 'release/build_wheels.py',
                     'release/render_verification.py', 'release/check_policy.py')
    for name in runtime_tools:
        copy_file(ROOT / 'scripts' / name, deploy / 'scripts' / name)
    for name in ('release.md', 'upgrade.md', 'compatibility.md', 'testing.md', 'release-scope.md', 'policy-sources.md',
                 'policy-authoring.md', 'policy-offline.md', 'global-state.md', 'releases/0.20.0.md'):
        copy_file(ROOT / 'docs' / name, deploy / 'docs' / name)
    wheels = build_wheels(output / 'wheels', projects=('robot-control', 'policy-sdk', 'connector-sdk'))
    components = []
    for wheel in wheels:
        with ZipFile(wheel) as archive:
            meta, = [p for p in archive.namelist() if p.endswith('.dist-info/METADATA')]
            metadata = BytesParser().parsebytes(archive.read(meta))
            name = metadata['Name']
            packages = {'robot-control': 'src', 'rc-policy-sdk': 'packages/policy-sdk/src',
                        'rc-connector-sdk': 'packages/connector-sdk/src'}
            # The setup/owner-aware down tools use lightweight modules on the
            # host. Extract these from the exact wheel used by the image.
            for item in archive.namelist():
                if item.endswith('.py') and '..' not in Path(item).parts and not Path(item).is_absolute():
                    target = deploy / packages[name] / item
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(archive.read(item))
            if name == 'rc-policy-sdk':
                notice, = [p for p in archive.namelist() if p.endswith('/LICENSE-transitions')]
                (deploy / 'packages/policy-sdk/LICENSE-transitions').write_bytes(archive.read(notice))
            components.append(dict(name=name, version=metadata['Version'], artifact='wheels/' + wheel.name,
                                   sha256=digest(wheel), python=metadata['Requires-Python'], abi='py3', os='any', arch='any'))
        copy_file(wheel, work / 'wheels' / wheel.name)
        if name != 'robot-control':
            copy_file(wheel, deploy / 'wheels' / wheel.name)
    (deploy / 'release/sdk-wheels.json').write_text(json.dumps(
        {p.name: digest(p) for p in sorted((deploy / 'wheels').glob('*.whl'))}, indent=2) + '\n')
    copy_file(ROOT / 'docker/ipc-anchor.py', work / 'ipc-anchor.py')
    return components


def build_images(output, work, components):
    tag = 'rc-r1-candidate-' + uuid.uuid4().hex[:12]
    rc_base = tag + ':rc-runtime'
    mock = output / 'connector-bundles/mock'
    build(rc_base, ROOT, ROOT / 'docker/rc.Dockerfile', '--target', 'runtime')
    images = []
    plans = [('robot-control', work, ROOT / 'docker/rc.release.Dockerfile',
              ['--build-context', 'rc-runtime=docker-image://' + rc_base]),
             ('ipc-anchor', work, ROOT / 'docker/ipc-anchor.release.Dockerfile', []),
             ('connector/mock', mock, mock / 'Dockerfile',
              ['--build-context', 'sdk-wheels=' + str(work / 'wheels')])]
    for name in ('hold', 'example'):
        root = output / 'bundles' / name
        plans.append(('policy/' + name, root, root / 'Dockerfile',
                      ['--build-context', 'sdk-wheels=' + str(work / 'wheels'), '--target', 'runtime']))
    for name, context, dockerfile, options in plans:
        label = tag + ':' + name.replace('/', '-')
        build(label, context, dockerfile, *options)
        info, = json.loads(capture(['docker', 'image', 'inspect', label]))
        probe = json.loads(capture(['docker', 'run', '--rm', '--entrypoint', 'python3', info['Id'], '-c',
              'import json,sys,sysconfig; print(json.dumps([sys.version.split()[0],sysconfig.get_config_var("SOABI")]))']))
        component = next((c for c in components if c['name'] == name), None)
        if component is None:
            if name.startswith('policy/'):
                spec = json.loads((context / 'bundle.json').read_text())
                version = spec['policy_version']
            else:
                version = next(c['version'] for c in components if c['name'] == 'robot-control')
            component = dict(name=name, version=version)
            components.append(component)
        component.update(image_digest=info['Id'], os=info['Os'], arch=info['Architecture'], python=probe[0], abi=probe[1])
        inventory = output / 'inventory' / (name.replace('/', '-') + '.txt')
        inventory.parent.mkdir(exist_ok=True)
        packages = capture(['docker', 'run', '--rm', '--network', 'none', '--entrypoint', 'dpkg-query',
                            info['Id'], '-W', '-f', '${binary:Package}=${Version}\n'])
        inventory.write_text(packages + '\n')
        component['os_packages'] = str(inventory.relative_to(output))
        if name.startswith('policy/'):
            hello = capture(['docker', 'run', '--rm', '--network', 'none', '--entrypoint', 'python', info['Id'],
                             '-c', """import json
from types import SimpleNamespace
from rc_policy_sdk.host import PolicyHost, PROTOCOL_VERSION, IMAGE_PROTOCOL_VERSION
host = PolicyHost('/workspace/policy', 'probe')
print(json.dumps(host.dispatch(SimpleNamespace(), dict(type='hello', protocol_version=PROTOCOL_VERSION,
                 image_protocol_version=IMAGE_PROTOCOL_VERSION))))"""])
            hello = json.loads(hello)
            component['sdk_version'] = hello['sdk_version']
            component['capabilities'] = sorted(k for k, v in hello.items() if v is True and k != 'healthy')
        images.append(label)
    subprocess.run(['docker', 'image', 'save', '-o', str(output / 'images.tar'), *images], check=True)


def write_image_catalog(output, components):
    """Render an image-only Compose definition and bind its metadata to that exact image."""
    deploy = output / 'deployment'
    inventory = {}
    for part in components:
        name = part['name']
        if not name.startswith(('policy/', 'connector/')):
            continue
        kind, source = name.split('/')
        directory = deploy / kind / source
        image = part['image_digest']
        compose = directory / 'compose.yaml'
        # Core example, hold and mock have no service-specific networks or mount requirements.
        compose.write_text(json.dumps({'services': {kind: {'image': image, 'restart': 'no'}}}, indent=2) + '\n')
        files = {'compose.yaml': digest(compose)}
        if kind == 'policy':
            files['bundle.json'] = digest(directory / 'bundle.json')
        inventory[name] = dict(image_digest=image, files=files)
    (deploy / 'release/image-catalog.json').write_text(
        json.dumps(dict(catalog_version=1, components=inventory), indent=2) + '\n')


def build_candidate(destination):
    destination = destination.resolve()
    if destination.exists():
        raise FileExistsError(f'candidate output already exists: {destination}')
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        output, work = Path(tmp) / 'release', Path(tmp) / 'context'
        output.mkdir()
        components = assemble(output, work)
        build_images(output, work, components)
        write_image_catalog(output, components)
        artifacts = {p.relative_to(output).as_posix(): digest(p) for p in sorted(output.rglob('*')) if p.is_file()}
        source = capture(['git', 'rev-parse', 'HEAD'])
        fingerprint = hashlib.sha256(json.dumps(artifacts, sort_keys=True).encode()).hexdigest()[:12]
        version = next(c['version'] for c in components if c['name'] == 'robot-control')
        manifest = dict(manifest_version=1, release_id=f'{version}-{source[:8]}-{fingerprint}', git_sha=source,
            source_dirty=bool(capture(['git', 'status', '--porcelain'])), built_at=datetime.now(timezone.utc).isoformat(),
            distribution='internal', components=components, artifacts=artifacts, config_schema=3, bundle_version=2,
            wire_version=1, image_protocol_version=1, capabilities=next(c['capabilities'] for c in components if c['name'] == 'policy/example'),
            provenance='deployment/licenses/manifest.json',
            inputs={p: digest(ROOT / p) for p in ('requirements/rc.lock', 'docker/rc.Dockerfile',
                'docker/textual-8.2.8-strip-divide.patch', 'docker/rc.release.Dockerfile',
                'connector/mock/Dockerfile.release', 'docker/ipc-anchor.release.Dockerfile')},
            verification=[dict(status='not-run', gate='release-certification',
                               reason='Candidate build alone does not certify control or hardware.')])
        (output / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
        output.rename(destination)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile', choices=['core'], default='core')
    parser.add_argument('--output', type=Path, required=True)
    build_candidate(parser.parse_args().output)
