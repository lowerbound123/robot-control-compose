#!/usr/bin/env python3
"""Check a single copied policy bundle. Direct and IPC checks require an installed SDK wheel."""
import argparse
import ast
import json
import os
from pathlib import Path, PurePosixPath
import shlex
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]


def check_class_entry(path):
    """Check the declared export without executing policy or model imports.

    Imported aliases are resolved and checked by the target interpreter during
    the direct/IPC check; static validation does not import business code.
    """
    tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
    compile(tree, str(path), 'exec')
    declared = False
    legacy = {'initialize', 'policy', 'reset_context', 'release'}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in legacy:
            raise ValueError(f'{path}:{node.lineno}: legacy function Policy entry is unsupported')
        if isinstance(node, ast.ClassDef) and node.name == 'Policy':
            declared = True
            for item in node.body:
                if (isinstance(item, ast.Assign)
                        and any(isinstance(target, ast.Name) and target.id == 'API_VERSION'
                                for target in item.targets)
                        and (not isinstance(item.value, ast.Constant)
                             or type(item.value.value) is not int or item.value.value != 2)):
                    raise ValueError(f'{path}:{item.lineno}: Policy API_VERSION must be 2')
        elif isinstance(node, ast.ImportFrom):
            declared |= any((alias.asname or alias.name) == 'Policy' for alias in node.names)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(target, ast.Name) and target.id == 'Policy' for target in targets):
                if not isinstance(node.value, ast.Name):
                    raise ValueError(f'{path}:{node.lineno}: Policy must export a class, not an instance or value')
                declared = True
    if not declared:
        raise ValueError(f'{path}: main.py must export Policy (class API v2)')


def static_check(folder):
    folder = Path(folder).resolve()
    from ruamel.yaml import YAML
    try:
        from rc_policy_sdk.bundle import load_bundle
    except ModuleNotFoundError:
        sys.path.insert(0, str(ROOT / 'packages/policy-sdk/src'))
        from rc_policy_sdk.bundle import load_bundle
    spec = load_bundle(folder)
    compose = YAML(typ='safe').load((folder / 'compose.yaml').read_text())
    build = compose['services']['policy']['build']
    if (folder / build['context']).resolve() != folder:
        raise ValueError(f'{folder}/compose.yaml: build context must be this bundle')
    dockerfile = folder / build.get('dockerfile', 'Dockerfile')
    if not dockerfile.resolve().is_relative_to(folder):
        raise ValueError(f'{dockerfile}: Dockerfile outside bundle')
    for label, value in build.get('additional_contexts', {}).items():
        if label == 'sdk-wheels' or (isinstance(value, str) and
                                     value.startswith('docker-image://') and '@sha256:' in value):
            continue
        path = (folder / value).resolve()
        if not path.is_dir() or not path.is_relative_to(folder):
            raise ValueError(f'{folder}/compose.yaml: nonlocal build input {value}')
    for line in dockerfile.read_text().replace('\\\n', ' ').splitlines():
        if line.lstrip().upper().startswith(('COPY ', 'ADD ')):
            operands = line.lstrip().split(None, 1)[1]
            options = []
            while operands.startswith('--'):
                option, operands = operands.split(None, 1)
                options.append(option)
            if any(option.startswith('--from=') for option in options):
                continue
            words = json.loads(operands) if operands.startswith('[') else shlex.split(operands)
            for source in words[:-1]:
                path = folder / source
                if not path.resolve().is_relative_to(folder) or not (path.exists() or any(folder.glob(source))):
                    raise ValueError(f'{dockerfile}: missing or nonlocal build input {source}')
    imports = [folder, folder / 'src']
    env = compose['services']['policy'].get('environment', {})
    env = dict(item.split('=', 1) for item in env if '=' in item) if isinstance(env, list) else env
    image_root = PurePosixPath(spec.image_policy_root)
    for value in (env.get('PYTHONPATH') or '').split(':'):
        source = PurePosixPath(value)
        if source.is_relative_to(image_root) and '..' not in source.parts:
            imports.append(folder / source.relative_to(image_root))
    own = {path.name if path.is_dir() else path.stem
           for base in imports if base.is_dir() for path in base.iterdir()
           if path.is_dir() or path.suffix == '.py'}
    for path in folder.rglob('*.py'):
        if any(part.startswith('.') or part in ('vendor', 'dependencies', '__pycache__') for part in path.relative_to(folder).parts):
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'), filename=str(path))):
            if isinstance(node, ast.ImportFrom) and node.level == 0:
                names = [node.module]
            elif isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            else:
                continue
            for name in names:
                top = name.split('.')[0]
                if top == 'robot_control' or top.startswith('rc_') and top != 'rc_policy_sdk' and top not in own:
                    raise ValueError(f'{path}:{node.lineno}: private external module {top}')
    check_class_entry(folder / spec.entry_file)
    return spec


def copy_for_callbacks(folder, target):
    # Ignore deployment-specific files in a checkout exactly as Git does. A standalone
    # exported bundle may have no repository, so always omit private template instances.
    ignored = set()
    if shutil.which('git'):
        git = subprocess.run(['git', '-C', str(folder), 'ls-files', '--others', '--ignored',
                              '--exclude-standard', '-z', '--', '.'], capture_output=True)
        if git.returncode == 0:
            ignored = {os.fsdecode(name) for name in git.stdout.split(b'\0') if name}
    runtime_files = shutil.ignore_patterns('.git', '.venv', '.codex', '__pycache__', '.pytest_cache',
                                          '*.pyc', '*.egg-info', 'build', 'dist', '*.env', '.env*', '*.local.*')

    def skip(parent, names):
        parent = Path(parent)
        template_instances = {name.removesuffix('.example') for name in names if name.endswith('.example')}
        return runtime_files(str(parent), names) | template_instances | {
            name for name in names if str((parent / name).relative_to(folder)) in ignored
        }

    shutil.copytree(folder, target, symlinks=True, ignore=skip)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--path', required=True, type=Path)
    parser.add_argument('--level', choices=('static', 'direct', 'ipc'), default='static')
    parser.add_argument('--python', default=sys.executable,
                        help='interpreter with installed rc-policy-sdk[test] and the policy dependencies (and host extra for IPC)')
    args = parser.parse_args(argv)
    folder = args.path.resolve()
    spec = static_check(folder)
    if args.level in ('direct', 'ipc'):
        python = shutil.which(args.python)
        if not python:
            parser.error(f'interpreter not found: {args.python}')
        env = {key: value for key, value in os.environ.items() if key not in ('PYTHONPATH', 'PYTHONHOME')}
        with tempfile.TemporaryDirectory(prefix='rc-bundle-') as tmp:
            target = Path(tmp) / 'policy' / folder.name
            copy_for_callbacks(folder, target)
            for path in target.rglob('*'):
                if path.is_symlink() and not path.resolve().is_relative_to(target):
                    raise ValueError(f'escaping symlink: {path.relative_to(target)}')
            scratch = Path(tmp) / 'fixture'
            scratch.mkdir()
            subprocess.run([python, '-I', '-m', 'rc_policy_sdk.testing', str(target), str(scratch),
                            '--mode', args.level, '--forbid-import-root', str(ROOT), '--forbid-import-root', str(folder)],
                           cwd=tmp, env=env, check=True, timeout=90)
    print(f'{spec.source_id}: {args.level} pass')


if __name__ == '__main__':
    main()
