import json
from types import SimpleNamespace

import pytest

from rc_policy_sdk.events import PolicyEvent
from rc_policy_sdk.runtime import PolicyRuntime
from robot_control.recording_writer import SessionFiles


def event(phase='info', payload=None):
    return PolicyEvent(1, 'unknown.plugin', 'diagnostic', 'q', phase, payload or {})


def test_sdk_allocates_distinct_ids_and_snapshots_payload():
    messages = []
    channel = SimpleNamespace(context_id='c', policy_events_v1=True, send=messages.append)
    runtime = PolicyRuntime(channel, {'context_id': 'c', 'generation': 2, 'config_version': 3})
    payload = {'arbitrary': [1]}
    first, second = (runtime.emit_event(event(payload=payload)) for _ in range(2))
    payload['arbitrary'].clear()
    assert first != second
    assert [message['event_id'] for message in messages] == [first, second]
    assert messages[0]['document']['payload'] == {'arbitrary': [1]}
    channel.policy_events_v1 = False
    with pytest.raises(RuntimeError, match='policy_events_v1'):
        runtime.emit_event(event())


@pytest.mark.parametrize('invalid', [
    PolicyEvent(True, 'a', 'event', None, 'info', {}),
    PolicyEvent(1, 'a', 'event', 'q', 'done', {}),
    PolicyEvent(1, 'a', 'event', 'q', 'begin', {'invalid': float('nan')}),
    PolicyEvent(1, 'a', 'event', None, 'info', {'keys': {1: 'a', '1': 'b'}}),
])
def test_invalid_events_fail_before_transport(invalid):
    with pytest.raises(ValueError):
        invalid.document()


def packet(event_id, phase='info', payload=None):
    return {'event': 'policy.event', 'instance_id': 'p-0', 'source_id': 'p',
            'context_id': 'context-1', 'config_version': 2, 'generation': 1,
            'event_id': event_id, 'document': event(phase, payload).document()}


def test_writer_deduplication_and_partial_intervals(tmp_path):
    session = SessionFiles(tmp_path / 's', 's', {}, run_id='run')
    try:
        first = packet('1', 'result', {'instance_id': 'forged', 'rc_run_id': 'fake'})
        session.event('policy_events', first)
        session.event('policy_events', {**first, 'timestamp_ns': 999})
        with pytest.raises(ValueError, match='different content'):
            session.event('policy_events', packet('1', 'end'))
        for key in ['2', '3']:
            session.event('policy_events', packet(key, 'info'))
    finally:
        session.close()
    rows = [json.loads(line) for line in (session.root / 'policy_events.jsonl').read_text().splitlines()]
    assert [row['event_id'] for row in rows[:-1]] == ['1', '2', '3']
    assert [row['received_sequence'] for row in rows[:-1]] == [1, 2, 3]
    assert all(row['rc_run_id'] == 'run' and row['instance_id'] == 'p-0' for row in rows)
    assert rows[0]['start_outside_recording']
    assert rows[-1]['event'] == 'policy.event_incomplete'
    assert rows[-1]['result_seen']
