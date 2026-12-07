"""Versioned recording identity and read-only checks of durable sessions."""
from contextlib import ExitStack
import csv
import json
import os
import subprocess
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from .recording_media import INDEX, STORAGE, SEGMENT_FRAMES, safe_video_path, segments

FORMAT_VERSION = 1


def _installed(name):
    try:
        return version(name)
    except PackageNotFoundError:
        return None


def _source_revision(directory):
    def git(*args):
        return subprocess.run(['git', '-C', str(directory), *args], capture_output=True,
                              check=True, timeout=3).stdout
    try:
        revision = git('rev-parse', 'HEAD').decode('ascii').strip()
        dirty = bool(git('status', '--porcelain', '--untracked-files=normal', '--', '.'))
    except (OSError, subprocess.SubprocessError, ValueError):
        return {'git_sha': None, 'source_dirty': None}
    return {'git_sha': revision, 'source_dirty': dirty}


def recording_identity(metadata):
    """Runs in the writer process. Only public provenance fields enter the session."""
    packages = {name: _installed(name) for name in ('robot-control', 'rc-policy-sdk', 'rc-connector-sdk')}
    manifest_path = os.environ.get('RC_RELEASE_MANIFEST')
    manifest = json.loads(Path(manifest_path).read_text()) if manifest_path else {}
    identity = {'mode': 'image' if manifest_path else 'source', 'installed_packages': packages,
                'release_id': manifest.get('release_id'),
                'components': [{key: item.get(key) for key in ('name', 'version', 'image_digest')}
                               for item in manifest.get('components', [])]}
    if manifest_path:
        identity.update({key: manifest.get(key) for key in ('git_sha', 'source_dirty')})
    else:
        identity.update({'git_sha': metadata['source_revision'], 'source_dirty': metadata.get('source_dirty')}
                        if metadata.get('source_revision') else _source_revision(Path(__file__).parent))
    sources = {}
    for member in metadata.get('instances', ()):
        source = member.get('source_id')
        if not source or source in sources or not member.get('directory'):
            continue
        directory = Path(member['directory'])
        bundle_file = directory / 'bundle.json'
        bundle = json.loads(bundle_file.read_text()) if bundle_file.is_file() else {}
        sources[source] = {'policy_version': bundle.get('policy_version'), 'directory': str(directory)}
        if not manifest_path or source in metadata.get('policy_dev', ()):
            sources[source].update(_source_revision(directory))
    return {**identity, 'policy_sources': sources}


def _rows(path):
    with path.open('rb') as stream:
        for number, raw in enumerate(stream, 1):
            if not raw.endswith(b'\n'):
                break  # An interrupted append did not commit a complete line.
            try:
                row = json.loads(raw)
                if not isinstance(row, dict):
                    raise ValueError('expected object')
            except (ValueError, UnicodeError) as exc:
                raise ValueError(f'{path.name}:{number}: invalid JSON record') from exc
            yield row


class _References:
    def __init__(self, root):
        self.root = root
        self.unavailable = {}
        self.unsealed = set()
        index = segments(root, unavailable=self.unavailable) if (root / INDEX).is_file() else ()
        self.sealed = {row['file']: row for row in index}
        for name in self.sealed:
            if not safe_video_path(root, name).is_file():
                raise ValueError(f'missing sealed segment {name}')

    def check(self, ref):
        if ref.get('storage') != STORAGE:
            return
        name, frame = ref.get('file'), ref.get('frame_index')
        if not isinstance(name, str) or type(frame) is not int or not 0 <= frame < SEGMENT_FRAMES:
            raise ValueError('invalid video frame reference')
        safe_video_path(self.root, name)
        entry = self.sealed.get(name)
        if entry is None:
            parts = Path(name).parts
            if len(parts) != 4 or not Path(name).stem.isdigit():
                raise ValueError('invalid segment name')
            stream, camera = parts[1:3]
            slot = int(Path(name).stem) * SEGMENT_FRAMES + frame
            if not (ref.get('missing') and slot < self.unavailable.get((stream, camera), 0)):
                self.unsealed.add(name)
            return
        if frame >= entry['frames']:
            raise ValueError(f'invalid frame reference {name}')
        if ref.get('sha256') and ref['sha256'] != entry['sha256'][frame]:
            raise ValueError(f'frame hash mismatch {name}')


def _identity(row):
    return row.get('record_session_id'), row.get('rc_run_id')


def _check_identity(row, identity):
    if identity is not None and _identity(row) != identity:
        raise ValueError('recording identity mismatch')


def _check_samples(root, identity, refs):
    sample_file = root / 'samples.jsonl'
    if not sample_file.exists() and identity is None:
        return 0
    count, previous = 0, None
    with ExitStack() as stack:
        states = _rows(root / 'state.jsonl')
        stack.callback(states.close)
        csv_rows = []
        for name in ('epos', 'qpos', 'control_epos', 'control_qpos'):
            stream = stack.enter_context((root / (name + '.csv')).open(newline=''))
            rows = csv.reader(stream)
            header = next(rows, [])
            if header[:3] != ['sample_id', 'timestamp_ns', 'monotonic_ns'] or len(header) != 17:
                raise ValueError(f'invalid sample CSV header {name}')
            csv_rows.append(rows)
        for sample in _rows(sample_file):
            _check_identity(sample, identity)
            number = sample.get('sample_id')
            if (sample.get('event') != 'sample_commit' or type(number) is not int
                    or number < 0 or previous is not None and number <= previous):
                raise ValueError('invalid sample_commit sequence')
            state = next(states, {})
            _check_identity(state, identity)
            prefix = [sample[key] for key in ('sample_id', 'timestamp_ns', 'monotonic_ns')]
            if [state.get(key) for key in ('sample_id', 'timestamp_ns', 'monotonic_ns')] != prefix:
                raise ValueError(f'missing durable state for sample {number}')
            for rows in csv_rows:
                row = next(rows, [])
                if len(row) != 17 or row[:3] != list(map(str, prefix)):
                    raise ValueError(f'missing durable CSV for sample {number}')
            for ref in sample.get('images', {}).values():
                refs.check(ref)
            count += 1
            previous = number
    return count


def verify_recording(root):
    root = Path(root)
    started = next(_rows(root / 'session.jsonl'), None)
    if not started or started.get('event') != 'record.started':
        raise ValueError('missing record.started')
    format_version = started.get('recording_format_version', 0)
    if type(format_version) is not int or format_version not in (0, FORMAT_VERSION):
        raise ValueError(f'unsupported recording_format_version {format_version!r}')
    identity = _identity(started) if format_version else None
    if identity is not None and not all(isinstance(item, str) and item for item in identity):
        raise ValueError('missing recording identity')
    refs = _References(root)
    count = _check_samples(root, identity, refs)
    bindings = {}
    for stream in ('policy', 'policy_events'):
        path = root / (stream + '.jsonl')
        if not path.exists():
            continue
        for row in _rows(path):
            _check_identity(row, identity)
            if stream == 'policy_events':
                context, instance = row.get('context_id'), row.get('instance_id')
                if not isinstance(context, str) or not context or not isinstance(instance, str) or not instance:
                    raise ValueError('missing policy event binding')
                binding = (instance, row.get('source_id'), row.get('runtime_id'), row.get('session_id'))
                if bindings.setdefault(context, binding) != binding:
                    raise ValueError('policy context identity mismatch')
            for ref in row.get('image_files', {}).values():
                refs.check(ref)
    return {'recording_format_version': format_version, 'committed_samples': count,
            'sealed_segments': len(refs.sealed), 'unavailable_streams': len(refs.unavailable),
            'unsealed_references': sorted(refs.unsealed)}
