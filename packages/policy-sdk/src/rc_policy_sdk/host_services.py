"""Host bindings for the transport-free policy service protocols."""
from contextlib import contextmanager
import copy
from pathlib import Path
from uuid import uuid4

from .context import PolicyCall, PolicyIdentity
from .events import PolicyEvent
from .image_data import ImageMetadata, PolicyImages
from .images import map_images
from .performance import trace
from .results import FinishRequest, PauseRequest
from .services import UnsupportedCapabilityError


class OnlinePolicyImages(PolicyImages):
    """Borrow the mapper's dict so its clear drops our ndarray references too."""

    def __init__(self, batch, identity):
        super().__init__(batch, {
            name: ImageMetadata(timestamp=value['timestamp'], shape=tuple(value['shape']),
                                dtype=str(batch[name].dtype))
            for name, value in batch.descriptors.items()
        })
        self._descriptors = batch.descriptors
        self._context_id = identity


@contextmanager
def mapped_policy_images(descriptors, context_id):
    with map_images(descriptors) as batch:
        yield OnlinePolicyImages(batch, context_id)


def policy_call(channel, message):
    metadata = message.get('runtime', {})
    return PolicyCall(
        observation_id=metadata.get('observation_id', str(message.get('request_id', 'initialization'))),
        consumed_actions=metadata.get('consumed_actions', 0),
        control_epoch=metadata.get('control_epoch', message.get('generation', 0)),
        config_version=message.get('config_version', channel.config_version),
        context_id=message.get('context_id', channel.context_id),
        action_stats=metadata.get('action_stats', {}),
        defer_action_transition=metadata.get('defer_action_transition', False),
        performance=trace(message),
    )


def result_control(control, supported):
    if control is None:
        return []
    if isinstance(control, PauseRequest):
        kind = 'pause'
        result = {'type': kind, 'reason': control.reason}
    elif isinstance(control, FinishRequest):
        kind = 'finish'
        result = {'type': kind, 'message': control.message, 'outcome': control.outcome}
    else:
        raise TypeError('invalid policy control request')
    if kind not in supported:
        raise UnsupportedCapabilityError(f'host does not support {kind} results')
    return [result]


class _Events:
    def __init__(self, owner):
        self._owner = owner

    def emit(self, event):
        owner = self._owner
        owner._check()
        channel = owner._channel
        if not channel.policy_events_v1:
            raise UnsupportedCapabilityError('host does not support policy events')
        if not isinstance(event, PolicyEvent):
            raise TypeError('emit expects a PolicyEvent')
        event_id = uuid4().hex
        channel.send({'type': 'structured_event', 'document': event.document(),
                      'event_id': event_id, 'context_id': owner.identity.context_id,
                      'config_version': channel.config_version})
        return event_id


class _Logs:
    def __init__(self, owner):
        self._owner = owner

    def log_table(self, output, level='info'):
        from .tables import normalize_table_output, table_document_text
        owner = self._owner
        owner._check()
        channel = owner._channel
        if not channel.table_output_v1:
            raise UnsupportedCapabilityError('host does not support table output')
        if not isinstance(level, str) or level.lower() not in ('trace', 'debug', 'info', 'warning', 'error', 'critical'):
            raise ValueError('invalid table log level')
        result, document = normalize_table_output(output)
        return channel.send_log({'type': 'log', 'level': level.lower(),
            'message': table_document_text(document), 'result': result, 'table_document': document,
            'context_id': owner.identity.context_id, 'config_version': channel.config_version})


class _ImageLeases:
    supported = True

    def __init__(self, owner):
        self._owner = owner

    def _rpc(self, method, **payload):
        self._owner._check()
        return self._owner._channel.rpc(method, context_id=self._owner.identity.context_id, **payload)

    def descriptors(self, images):
        self._owner._check()
        if (not isinstance(images, OnlinePolicyImages)
                or images._context_id != self._owner.identity.context_id):
            raise ValueError('shared image descriptors require this context\'s online images')
        return copy.deepcopy(images._descriptors)

    def register_remote(self, remote_id, endpoint, owner_id, model_id, instance_id=None):
        return self._rpc('register', remote_id=remote_id, endpoint=endpoint,
                         owner_id=owner_id, model_id=model_id, instance_id=instance_id)

    def update_remote(self, remote_id, generation):
        return self._rpc('generation', remote_id=remote_id, generation=generation)

    def retain_remote(self, remote_id, request_id, descriptors):
        return self._rpc('retain', remote_id=remote_id, request_id=request_id, images=descriptors)

    def release_images(self, remote_id, request_id):
        return self._rpc('released', remote_id=remote_id, request_id=request_id)


class HostPolicyServices:
    """One revocable context binding, valid through the policy's close method."""

    def __init__(self, channel, *, source_id, instance_id, policy_root):
        self.identity = PolicyIdentity(source_id, instance_id, channel.context_id)
        self.policy_root = Path(policy_root).resolve()
        self._channel = channel
        self._globals = getattr(channel, 'global_proxy', None)
        self._closed = False
        self.events = _Events(self)
        self.logs = _Logs(self)
        self.image_leases = _ImageLeases(self)

    @property
    def config_version(self):
        return self._channel.config_version

    @config_version.setter
    def config_version(self, value):
        self._check()
        self._channel.config_version = value

    def _check(self):
        if (self._closed or self.identity.context_id != self._channel.context_id
                or getattr(self._channel, '_closed', False)):
            raise RuntimeError('policy context is no longer active')

    @property
    def globals(self):
        self._check()
        if self._globals is None:
            raise UnsupportedCapabilityError('host does not support global state')
        return self._globals

    def close(self):
        self._closed = True
