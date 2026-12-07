import json

import pytest

from robot_control.recording_media import STORAGE
from robot_control.recording_schema import verify_recording
from robot_control.recording_writer import SessionFiles


def test_version_and_source_identity_are_persisted_in_metadata(tmp_path, monkeypatch):
    manifest = tmp_path / 'manifest.json'
    manifest.write_text(json.dumps({'release_id': 'r1', 'git_sha': 'abc', 'extra': 'private',
                                    'components': [{'name': 'robot-control', 'version': 'x',
                                                    'image_digest': 'sha256:abc', 'credential': 'private'}]}))
    monkeypatch.setenv('RC_RELEASE_MANIFEST', str(manifest))
    session = SessionFiles(tmp_path / 's', 'id', {}, run_id='run')
    session.close()
    meta = json.loads((session.root / 'configs/initial.json').read_text())
    assert meta['recording_format_version'] == 1
    assert meta['build_identity']['release_id'] == 'r1'
    assert 'private' not in json.dumps(meta)
    assert verify_recording(session.root)['committed_samples'] == 0


def test_legacy_is_read_only_unknown_version_rejected(tmp_path):
    header = tmp_path / 'session.jsonl'
    header.write_text('{"event":"record.started"}\n')
    original = header.stat()
    assert verify_recording(tmp_path)['recording_format_version'] == 0
    assert header.stat().st_mtime_ns == original.st_mtime_ns
    header.write_text('{"event":"record.started","recording_format_version":2}\n')
    with pytest.raises(ValueError, match='unsupported'):
        verify_recording(tmp_path)


def test_prefix_checks_identity_csv_and_unsealed_references(tmp_path):
    session = SessionFiles(tmp_path / 's', 'id', {}, run_id='run')
    session.close()
    bound = {'record_session_id': 'id', 'rc_run_id': 'run', 'sample_id': 1, 'timestamp_ns': 100, 'monotonic_ns': 200}
    name = 'video_raw/samples/head/000000.mkv'
    sample = {**bound, 'event': 'sample_commit',
              'images': {'head': {'storage': STORAGE, 'file': name, 'frame_index': 0}}}
    def put(name, row):
        (session.root / name).write_text(json.dumps(row) + '\n')
    put('samples.jsonl', sample)
    put('state.jsonl', bound)
    for name_csv in ('epos', 'qpos', 'control_epos', 'control_qpos'):
        with (session.root / (name_csv + '.csv')).open('a') as out:
            out.write('1,100,200' + ',' * 14 + '\n')
    with (session.root / 'samples.jsonl').open('a') as out:
        out.write('{"sample_id":')
    result = verify_recording(session.root)
    assert result['committed_samples'] == 1 and result['unsealed_references'] == [name]
    put('state.jsonl', {**bound, 'rc_run_id': 'other'})
    with pytest.raises(ValueError, match='identity'):
        verify_recording(session.root)
    put('state.jsonl', bound)
    csv_file = session.root / 'control_qpos.csv'
    csv_file.write_text(csv_file.read_text().splitlines()[0] + '\n')
    with pytest.raises(ValueError, match='durable'):
        verify_recording(session.root)
