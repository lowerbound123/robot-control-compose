"""Run a candidate gate and render evidence tied to the exact manifest bytes."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shlex
import subprocess
import sys
from xml.etree import ElementTree

# A missing runner or independently scheduled check always stays visible.
CORE_GATES = ('core-images', 'development-overrides', 'mock-control-lease-exit', 'example-self-chain',
              'upgrade-rollback')
GATES = {
    'core-images': '尚缺核心镜像回调与包版本验证',
    'development-overrides': '尚缺整目录、单文件和移除覆盖后的镜像验证',
    'mock-control-lease-exit': '尚缺 mock 生命周期与 reader 退出证据',
    'example-self-chain': '尚缺两个实例的 worker 与 context 证据',
    'upgrade-rollback': '尚缺暂停激活与故障恢复演练',
    'webui': '未选择 WebUI 浏览器环境',
    'provider': '未提供真实 provider 服务环境',
    'gpu': '未提供模型资产与 GPU runner',
    'ros': '未提供 ROS 模拟环境',
    'hardware': '等待操作者进行真机验收',
}


def binding(manifest):
    data = manifest.read_bytes()
    item = json.loads(data)
    return {'release_id': item['release_id'], 'git_sha': item['git_sha'], 'source_dirty': item['source_dirty'],
            'manifest_sha256': hashlib.sha256(data).hexdigest(),
            'image_digests': {c['name']: c['image_digest'] for c in item['components'] if 'image_digest' in c}}


def file_digest(path):
    hasher = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(65536), b''):
            hasher.update(chunk)
    return hasher.hexdigest()


def evidence(manifest, directory, gate, command, junit=None, environment=None):
    if not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,80}', gate) or not command:
        raise ValueError('gate name and command required')
    identity = binding(manifest)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f'{gate}.log'
    if junit and junit.exists():
        raise FileExistsError(f'use a fresh JUnit output: {junit}')
    started = datetime.now(timezone.utc).isoformat()
    with path.open('xb') as out:
        try:
            exit_code = subprocess.run(command, stdout=out, stderr=subprocess.STDOUT).returncode
        except OSError as exc:
            out.write(str(exc).encode())
            exit_code = 1
    status = 'pass' if exit_code == 0 else 'fail'
    reason = '' if exit_code == 0 else f'exit {exit_code}'
    counts = {}
    if junit:
        try:
            cases = list(ElementTree.parse(junit).iter('testcase'))
            skipped = [s.get('message', 'skipped') for case in cases for s in case.findall('skipped')]
            failed = sum(case.find('error') is not None or case.find('failure') is not None for case in cases)
            counts = {'pass': len(cases) - len(skipped) - failed, 'skip': len(skipped), 'fail': failed}
            if not cases or failed:
                status, reason = 'fail', 'no collected cases or JUnit reports failures'
            elif skipped and status == 'pass':
                status, reason = 'skip', ' | '.join(sorted(set(skipped)))
        except (ElementTree.ParseError, OSError) as exc:
            status, reason = 'fail', f'missing or invalid JUnit evidence: {exc}'
    row = {'gate': gate, 'status': status, 'reason': reason, 'candidate': identity, 'command': command,
           'environment': {'platform': platform.platform(), 'python': sys.version.split()[0],
                           'profile': dict(environment or ()),
                           'inputs': {key: os.environ[key] for key in ('RC_TEST_CANDIDATE', 'RC_TEST_EXAMPLE_IMAGE')
                                      if key in os.environ}},
           'started_at': started, 'finished_at': datetime.now(timezone.utc).isoformat(),
           'log': path.name, 'log_sha256': file_digest(path), 'counts': counts}
    (directory / f'{gate}.json').write_text(json.dumps(row, indent=2, ensure_ascii=False) + '\n')
    return row


def report(manifest, directory, *, require_core=False):
    identity = binding(manifest)
    rows = {}
    for file in sorted(directory.glob('*.json')):
        row = json.loads(file.read_text())
        if row.get('candidate') != identity:
            raise ValueError(f'{file.name}: evidence belongs to a different candidate')
        gate = row['gate']
        if file.stem != gate or row['log'] != gate + '.log' or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,80}', gate):
            raise ValueError(f'{file.name}: invalid evidence identity')
        if row['status'] not in ('pass', 'fail', 'skip', 'not-run') or file_digest(directory / row['log']) != row['log_sha256']:
            raise ValueError(f'{file.name}: invalid evidence or log checksum')
        rows[gate] = row
    pending = [gate for gate in CORE_GATES if rows.get(gate, {}).get('status') != 'pass']
    if require_core and pending:
        raise ValueError('core certification incomplete: ' + ', '.join(pending))
    certification = '核心候选门禁待完成。' if pending else '该候选已通过列出的核心门禁。'
    lines = [f"# {identity['release_id']} 验证记录", '', certification, '',
             f"Git `{identity['git_sha']}`，源码 dirty 为 `{identity['source_dirty']}`。",
             f"清单 SHA-256 为 `{identity['manifest_sha256']}`。", '', '## 镜像', '']
    lines.extend(f'- {name} `{digest}`' for name, digest in identity['image_digests'].items())
    lines += ['', '## 验证层级', '']
    for gate in dict.fromkeys([*GATES, *rows]):
        row = rows.get(gate)
        if row is None:
            lines.append(f'- **{gate}** · not-run · {GATES[gate]}')
        else:
            lines += [f"- **{gate}** · {row['status']} · {row['reason'] or 'completed'}",
                      f"  - `{shlex.join(row['command'])}`",
                      f"  - {row['environment']['platform']} · Python {row['environment']['python']}",
                      f"  - [运行日志]({row['log']}) · SHA-256 `{row['log_sha256']}`"]
            for key, value in row['environment'].get('profile', {}).items():
                lines.append(f'  - {key} `{value}`')
            for key, value in row['environment'].get('inputs', {}).items():
                lines.append(f'  - `{key}={value}`')
            if row['counts']:
                lines.append(f"  - JUnit {json.dumps(row['counts'], sort_keys=True)}")
    return '\n'.join(lines) + '\n'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', required=True, type=Path)
    parser.add_argument('--directory', required=True, type=Path)
    commands = parser.add_subparsers(dest='action', required=True)
    run = commands.add_parser('run')
    run.add_argument('--gate', required=True, choices=list(GATES))
    run.add_argument('--junit', type=Path)
    run.add_argument('--environment', metavar='KEY=VALUE', action='append', default=[],
                     help='non-secret runner details such as model revision, CUDA or ROS version')
    run.add_argument('command', nargs=argparse.REMAINDER)
    summary = commands.add_parser('render')
    summary.add_argument('--require-core', action='store_true', help='fail if any required core gate lacks a pass')
    args = parser.parse_args()
    if args.action == 'run':
        cmd = args.command[1:] if args.command[:1] == ['--'] else args.command
        environment = {}
        for item in args.environment:
            key, sep, value = item.partition('=')
            if not sep or not key or not value or key in environment:
                parser.error('--environment requires distinct KEY=VALUE entries')
            environment[key] = value
        row = evidence(args.manifest, args.directory, args.gate, cmd, args.junit, environment)
        print(f"{row['gate']} {row['status']} {row['reason']}", flush=True)
        if row['status'] != 'pass':
            print((args.directory / row['log']).read_text(errors='replace')[-4000:], file=sys.stderr)
            return 1
    else:
        result = report(args.manifest, args.directory, require_core=args.require_core)
        (args.directory / 'REPORT.md').write_text(result)
        print(result)


if __name__ == '__main__':
    raise SystemExit(main())
