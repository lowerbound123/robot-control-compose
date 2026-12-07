"""Select PR checks from a merge-base diff. Every subprocess receives argv directly."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[2]
# Some public boundaries span modules with names different from their tests.
BOUNDARIES = {
    'recording': ('recording_writer', 'recording_schema'),
    'controller': ('lifecycle_messages', 'example_controller'),
    'release_state': ('release_rollback', 'release_upgrade'),
    'policy_sources': ('external_policy_sources', 'instance_save'),
    'policy_catalog': ('policy_catalog_v3', 'external_policy_sources'),
    'policy_setup': ('external_policy_sources',),
    'policy_migrations': ('policy_migrations',),
    'config_files': ('setup_config', 'policy_migrations'),
    'deployment_profile': ('deployment_modes',),
    'events': ('policy_events',),
    'render_verification': ('release_ci',),
    'ci_scope': ('release_ci',),
    'upgrade': ('release_rollback', 'release_upgrade'),
}


def select(changes):
    core, policies = set(), set()
    sdk = web = False
    for name in changes:
        path = Path(name)
        if name.startswith(('docs/', 'release/verification/')) or path.suffix == '.md':
            continue
        if name.startswith('webui/'):
            web = True
            continue
        if name.startswith('policy/') and len(path.parts) >= 3:
            source = path.parts[1]
            if not re.fullmatch(r'[A-Za-z0-9_-]+', source):
                raise ValueError(f'invalid policy directory: {source!r}')
            if (ROOT / 'policy' / source / 'main.py').is_file():
                policies.add(source)
            else:
                core.add('tests/test_policy_catalog_v3.py')
            continue
        if name.startswith('tests/') and path.name.startswith('test_') and (ROOT / path).is_file():
            core.add(name)
            continue
        if name.startswith(('schemas/', 'policy-contract-tests/')):
            sdk = True
        if name.startswith('packages/'):
            sdk = True
            policies.update(('example', 'hold'))
        is_release = name.startswith(('scripts/release/', 'release/', '.github/workflows/', 'policy-contract-tests/'))
        if is_release:
            core.update(('tests/test_release_ci.py', 'tests/test_release_upgrade.py'))
        if not name.startswith(('src/', 'packages/', 'scripts/', 'connector/', 'docker/', 'requirements/')) and not is_release:
            if name in ('pyproject.toml', 'compose.yaml', 'compose.release.yaml', 'setup.sh'):
                core.add('tests/test_deployment_modes.py')
            continue
        exact = f'tests/test_{path.stem}.py'
        if (ROOT / exact).is_file():
            core.add(exact)
        matches = [tests for prefix, tests in BOUNDARIES.items() if path.stem.startswith(prefix)]
        core.update(f'tests/test_{test}.py' for tests in matches for test in tests)
        if name.startswith('packages/connector-sdk/') or name.startswith('connector/'):
            core.update(('tests/test_connector_buffer.py', 'tests/test_sdk_wire_conformance.py'))
        elif name.startswith('packages/policy-sdk/'):
            core.update(('tests/test_sdk_wire_conformance.py', 'tests/test_policy_v2_offline.py',
                         'tests/test_policy_v2_review.py'))
        elif not matches and not (ROOT / exact).is_file() and not is_release:
            core.add('tests/test_example_controller.py')
    return {'core': sorted(core), 'policies': sorted(policies), 'web': web, 'sdk': sdk}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('base', help='merge base or target commit')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    raw = subprocess.check_output(['git', 'diff', '--name-only', '-z', '--no-renames', f'{args.base}...HEAD', '--'], cwd=ROOT)
    selected = select(os.fsdecode(item) for item in raw.split(b'\0') if item)
    if args.output:
        with args.output.open('a') as out:
            for key, value in selected.items():
                print(key + '=' + json.dumps(value, separators=(',', ':')), file=out)
    else:
        print(json.dumps(selected, indent=2))


if __name__ == '__main__':
    main()
