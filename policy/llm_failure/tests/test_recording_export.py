import json
from pathlib import Path
import shutil

import pytest

from rc_llm_failure.recording_export import export, legacy_rows


def test_authoritative_identity_collection_boundaries_and_pending_requests(tmp_path):
    fixture = Path(__file__).parent / 'fixtures' / 'recording_events.jsonl'
    shutil.copyfile(fixture, tmp_path / 'policy_events.jsonl')
    destination = tmp_path / 'llm_failure.jsonl'
    export(tmp_path, destination)
    old, end, running, pending = [json.loads(line) for line in destination.read_text().splitlines()]
    assert old['policy_instance_id'] == 'llm_failure-1' and old['rc_run_id'] == 'run'
    assert (old['policy_runtime_id'], old['policy_session_id']) == ('runtime-42', 'host-session')
    assert old['start_outside_recording'] and end['start_outside_recording']
    assert end['event'] == 'llm_failure.collection.accepted' and not end['terminal_outside_recording']
    assert running['query_id'] == 'http-pending' and not running['request_terminal_seen']
    assert pending['query_id'] == 'collection-pending' and pending['request_terminal_seen']
    assert all(row['event'] == 'llm_failure.recording_incomplete' and row['end_outside_recording']
               for row in (running, pending))
    with pytest.raises(FileExistsError):
        export(tmp_path, destination)


def test_reads_existing_legacy_recording_without_rewriting(tmp_path):
    legacy = tmp_path / 'llm_failure.jsonl'
    legacy.write_text('{"event":"llm_failure.request.started","query_id":"q"}\n')
    original = legacy.stat()
    export(tmp_path, legacy)
    assert list(legacy_rows(tmp_path)) == [{'event': 'llm_failure.request.started', 'query_id': 'q'}]
    assert legacy.stat().st_mtime_ns == original.st_mtime_ns
