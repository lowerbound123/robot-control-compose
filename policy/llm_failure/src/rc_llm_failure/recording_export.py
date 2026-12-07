"""Read legacy rows or project structured policy events into the legacy stream."""
import argparse
import json
import os
from pathlib import Path
import tempfile


def _rows(path):
    with path.open(encoding='utf-8') as stream:
        for line in stream:
            if not line.endswith('\n'):
                break
            yield json.loads(line)


def legacy_rows(session):
    session = Path(session)
    events = session / 'policy_events.jsonl'
    if not events.is_file():
        yield from _rows(session / 'llm_failure.jsonl')
        return
    for row in _rows(events):
        doc = row.get('document', row)
        if doc.get('namespace') != 'llm_failure':
            continue
        identity = {f'policy_{key}': row[key] for key in ('instance_id', 'runtime_id', 'session_id',
                    'host_instance_id', 'deployment_id', 'generation', 'config_version') if key in row}
        identity.update(rc_run_id=row['rc_run_id'], record_session_id=row['record_session_id'])
        if row['event'] == 'policy.event_incomplete':
            yield {**identity, 'kind': 'llm_failure', 'event': 'llm_failure.recording_incomplete',
                   'query_id': row['request_id'], 'request_terminal_seen': row['result_seen'],
                   'last_event': row['last_event'], 'reason': row['reason'],
                   'start_outside_recording': row['start_outside_recording'], 'end_outside_recording': True}
        elif row['event'] == 'policy.event':
            result = {**doc['payload'], **identity, 'event': doc['event'], 'query_id': doc['request_id'],
                      'received_at': row.get('time'), 'received_timestamp_ns': row.get('timestamp_ns'),
                      'received_monotonic_ns': row.get('monotonic_ns')}
            if doc['request_id'] is None:
                result['request_identity_missing'] = True
            else:
                result['start_outside_recording'] = row['start_outside_recording']
            if doc['phase'] == 'end':
                result['terminal_outside_recording'] = row['result_outside_recording']
            yield result


def export(session, destination):
    session, destination = Path(session), Path(destination)
    if destination.resolve() in {(session / name).resolve() for name in ('policy_events.jsonl', 'session.jsonl')}:
        raise ValueError('output would overwrite recording input')
    if not (session / 'policy_events.jsonl').exists() and destination.resolve() == (session / 'llm_failure.jsonl').resolve():
        return
    # Link the completed file exclusively. Existing recordings and outputs are immutable.
    temporary = tempfile.NamedTemporaryFile(mode='w', dir=destination.parent, delete=False, encoding='utf-8')
    try:
        with temporary:
            for row in legacy_rows(session):
                temporary.write(json.dumps(row, ensure_ascii=False, separators=(',', ':')) + '\n')
            temporary.flush()
            os.fsync(temporary.fileno())
        os.link(temporary.name, destination)
    finally:
        os.unlink(temporary.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('session', type=Path)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    export(args.session, args.output or args.session / 'llm_failure.jsonl')


if __name__ == '__main__':
    main()
