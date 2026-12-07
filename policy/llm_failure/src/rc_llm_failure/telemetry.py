"""Map provider diagnostics to the public policy event contract."""
from rc_policy_sdk.events import PolicyEvent


_PHASES = {
    'llm_failure.request.started': 'begin',
    'llm_failure.request.completed': 'result',
    'llm_failure.request.error': 'result',
    'llm_failure.collection.timeout': 'info',
    'llm_failure.collection.accepted': 'end',
    'llm_failure.collection.discarded': 'end',
}


def policy_event(metadata):
    payload = dict(metadata)
    name = payload.pop('event')
    return PolicyEvent(1, 'llm_failure', name, payload.pop('query_id'), _PHASES[name], payload)
