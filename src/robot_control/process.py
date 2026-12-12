"""Remote policy session; liveness never substitutes for reader exit proof."""
from collections import OrderedDict, deque
import copy
import math
from pathlib import Path
import threading
import time
import uuid

from rc_policy_sdk.commands import COMMAND_EFFECTS, check_command_effects, command_specs, validate_arguments
from rc_policy_sdk.configuration import apply_candidate, apply_patch, prepare_patch, same_config, validate_candidate
from rc_policy_sdk.config_export import validate_export
from rc_policy_sdk.control import RUNTIME_TOOLS, control_requests, runtime_tools
from rc_policy_sdk.wire import encode_message
from rc_policy_sdk.performance import KEY as PERFORMANCE_KEY, trace
from .host_client import HostClient
from .lifecycle_service import deadline_lock
from .monitor_client import MonitorClient


def _trace_payload(value):
    """Snapshot mutable containers, leaving immutable sensor/action values alone."""
    if isinstance(value, dict):
        return {key: _trace_payload(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_trace_payload(item) for item in value]
    return value


def _inference_trace_context(request):
    runtime = request.get('runtime', {})
    runtime = runtime if isinstance(runtime, dict) else {}
    context = {key: request.get(key) for key in ('request_id', 'generation', 'config_version')}
    context['observation_id'] = runtime.get('observation_id', str(request.get('request_id')))
    context.update({key: runtime[key] for key in ('chain_id', 'chain_request_id', 'cell') if key in runtime})
    context['started_at'] = time.monotonic()
    return context


def _emit_inference_trace(callback, instance_id, source_id, kind, context, data, **extras):
    """The caller supplies a nonblocking sink; instrumentation never owns I/O."""
    if callback is None:
        return
    try:
        payload = ({key: value for key, value in data.items() if key != PERFORMANCE_KEY}
                   if trace(data) is not None else data)
        event = {'event': 'policy.' + kind, 'instance_id': instance_id, 'source_id': source_id,
                 **{key: value for key, value in context.items() if key != 'started_at'},
                 'timestamp_ns': time.time_ns(), 'monotonic_ns': time.monotonic_ns(),
                 'data': _trace_payload(payload), **extras}
        if kind != 'start':
            event['elapsed_s'] = max(0., time.monotonic() - context['started_at'])
        callback(event)
    except Exception:
        pass


class CandidateRejected(ValueError):
    """The policy explicitly rejected a candidate before any release."""


class PolicyProcess(MonitorClient):
    def __init__(self, policy_dir, config, config_version=1, *, host_socket=None, endpoint=None, exit_authority=None,
                 init_timeout_s=600, inference_timeout_s=60, release_timeout_s=30, on_log=None, global_state=None, on_trace=None,
                 on_log_event=None, on_performance=None, ready_event=None):
        from rc_policy_sdk.catalog import instance_id
        instance_id(config.get('id'))
        self.endpoint = endpoint
        self.exit_authority = exit_authority
        self.expected_host = (dict(deployment_id=endpoint.deployment_id, run_id=endpoint.run_id,
                                   generation=endpoint.generation) if endpoint else None)
        for value in (init_timeout_s, inference_timeout_s, release_timeout_s):
            if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value) or value <= 0:
                raise ValueError('policy timeout must be positive and finite')
        encode_message(config)
        self.policy_dir, self.config, self.config_version = Path(policy_dir), config, config_version
        self.config_export = self._configure_export = None
        self.init_timeout_s, self.inference_timeout_s, self.release_timeout_s = init_timeout_s, inference_timeout_s, release_timeout_s
        self.on_log = on_log
        self.on_log_event = on_log_event
        self.on_trace = on_trace
        self.on_performance = on_performance
        self.ready_event = ready_event
        self._trace_requests = OrderedDict()
        self.global_state = global_state
        self.host_socket = host_socket or (endpoint.socket if endpoint else None)
        if not self.host_socket: raise ValueError('policy host socket is not configured')
        self.session_id = uuid.uuid4().hex
        self.runtime_id = None
        self.host = None
        self._pid = None
        self._condition = threading.Condition(threading.RLock())
        self._operation_lock = threading.Lock()
        self._path_completion_lock = threading.Lock()
        self._launch_lock = threading.Lock()
        self._close_lock = threading.Lock()
        self._state = 'new'
        self._ready = False
        self._failure = None
        self._responses, self._command_responses, self._observation_responses = deque(), deque(), deque()
        self._acks, self._command_calls = {}, {}
        self._init_monitor()
        self.resources = None
        self.command_specs = command_specs(config)
        self._reinitialize_enabled = any(spec.get("effect") == "reinitialize_policy" for spec in self.command_specs.values())
        self.context_id = uuid.uuid4().hex
        self.supports_connector_switch = False
        self._context_enabled = True
        self._reinitializing = False
        self.release_dispatched = False
        self._release_confirmed = False
        self.supports_commands = self.supports_observe = False
        self.supports_configure = False
        self.supports_resume_context = False
        self.supports_table_output = False
        self._log_pending_version = None
        self._configure_fenced = self._configure_failed = self._configure_committed = False
        self._configure_prepared = None
        self._configure_applied_version = None
        self.runtime_tools = frozenset()
        self._commands_blocked = self._command_fatal = False
        self._inflight = self._observation = None
        self._pending_operation = False
        self._operation_number = 0
        self._forced = False
        self.release_error = None
        self.cleanup_confirmed = False
        self._submitted_load = False

    @property
    def pid(self): return self._pid

    @property
    def has_readers(self): return self._submitted_load and not self.cleanup_confirmed

    @property
    def runnable(self): return self._state == 'running' and self._context_enabled and not self._failure and not self._configure_failed and not self.cleanup_confirmed

    @property
    def alive(self): return self.has_readers

    def _log(self, message):
        if self.on_log:
            try: self.on_log(message)
            except Exception: pass

    def _log_packet(self, packet):
        if self.on_trace:
            try:
                self.on_trace({**packet, 'event':'policy.stdout', 'instance_id':self.config['id'],
                    'source_id':self.policy_dir.name, 'config_version':self.config_version,
                    'timestamp_ns':time.time_ns(), 'monotonic_ns':time.monotonic_ns()})
            except Exception:
                pass
        self._log(packet['message'])

    def _log_binding(self, packet, capability='table_output_v1'):
        """Read a publication binding while holding the short receive lock."""
        message = packet['event']
        # Diagnostics from the new initializing context may precede ready/ACK
        # and publication. Failed initialization diagnostics remain observable.
        if (not getattr(self.host, capability, False)
                or (self.runtime_id is not None and packet.get('runtime_id') != self.runtime_id)
                or packet.get('session_id') != self.session_id
                or message.get('context_id') != self.context_id
                or type(message.get('config_version')) is not int
                or message['config_version'] not in (self.config_version, self._log_pending_version)):
            return
        return (packet['runtime_id'], self.session_id, self.context_id, message['config_version'],
                self.config['id'], self.policy_dir.name, self.host, self.host.instance_id)

    def _structured_event(self, packet):
        from rc_policy_sdk.events import PolicyEvent
        message = packet['event']
        with self._condition:
            binding = self._log_binding(packet, 'policy_events_v1')
            if binding is None or self.on_trace is None:
                return
        event_id = message.get('event_id')
        if not isinstance(event_id, str) or not event_id or len(event_id) > 256:
            raise ValueError('invalid policy event identity')
        try:
            document = PolicyEvent(**message['document']).document()
        except (KeyError, TypeError) as exc:
            raise ValueError('invalid structured policy event') from exc
        event = {'event': 'policy.event', 'instance_id': binding[4], 'source_id': binding[5],
                 'runtime_id': binding[0], 'session_id': binding[1], 'context_id': binding[2],
                 'config_version': binding[3], 'host_instance_id': binding[7],
                 'deployment_id': packet.get('deployment_id'), 'generation': packet.get('generation'),
                 'timestamp_ns': time.time_ns(), 'monotonic_ns': time.monotonic_ns(),
                 'event_id': event_id, 'document': document}
        with self._condition:
            if self._log_binding(packet, 'policy_events_v1') != binding:
                return
        self.on_trace(event)

    def _policy_log_packet(self, packet):
        with self._condition:
            binding = self._log_binding(packet)
            if binding is None:
                return
            self.runtime_id = binding[0]
        message = packet['event']
        from .secret_config import public_message, public_value
        from .table_output import public_json_fields, public_table_fields
        try:
            if 'table_document' in message:
                try:
                    fields = public_table_fields(message['result'], message['table_document'])
                except (TypeError, ValueError, RecursionError):
                    fields = public_json_fields(message['result'])
            elif message.get('log_event') == 'sdk.log_gap':
                fields = {'message': public_message(str(message.get('message', 'SDK log records dropped')))}
            else:
                return
            metadata = public_value({key: message[key] for key in (
                'level', 'context_id', 'config_version', 'request_id', 'generation',
                'log_event', 'stage', 'count', 'count_saturated') if key in message})
            event = {
                **metadata,
                **fields, 'event': 'policy.log', 'instance_id': binding[4], 'source_id': binding[5],
                'runtime_id': binding[0], 'session_id': binding[1],
                'host_instance_id': binding[7],
                'timestamp_ns': time.time_ns(), 'monotonic_ns': time.monotonic_ns()}
        except (KeyError, TypeError, ValueError):
            return
        with self._condition:
            # A context/runtime/config commit may have happened while preparing
            # the full public snapshot. Recheck before publishing its old data.
            if self._log_binding(packet) != binding:
                return
            on_trace, on_log_event = self.on_trace, self.on_log_event
        if on_trace:
            try: on_trace(event)
            except Exception: pass
        if on_log_event:
            try: on_log_event(event)
            except Exception: pass
        else:
            self._log(event['message'])

    def _trace_key(self, message, runtime_id=None):
        return (self.runtime_id if runtime_id is None else runtime_id,
                *(message.get(key) for key in ('request_id', 'generation', 'config_version')))

    def _performance_event(self, stage, perf, message, **values):
        if perf is not None and self.on_performance is not None:
            try:
                self.on_performance(stage, trace=perf, instance_id=self.config['id'],
                    source_id=self.policy_dir.name, request_id=message.get('request_id'),
                    generation=message.get('generation'), config_version=message.get('config_version'), **values)
            except Exception:
                pass  # Optional diagnostics must never alter request delivery.

    def _trace(self, kind, message, *, runtime_id=None, **extras):
        if self.on_trace is not None:
            try:
                try:
                    context = self._trace_requests.get(self._trace_key(message, runtime_id))
                except TypeError:
                    context = None  # Malformed stale identity remains discardable.
                if context is None:
                    context = _inference_trace_context(message)
                _emit_inference_trace(self.on_trace, self.config['id'], self.policy_dir.name,
                                      kind, context, message, **extras)
            except Exception:
                pass

    def _trace_close(self):
        with self._condition:
            if self._inflight and not self._inflight.get('timed_out') and not self._inflight.get('trace_cancelled'):
                self._trace('cancel', {**{key: self._inflight[key] for key in ('request_id', 'generation', 'config_version')},
                                       'type': 'cancelled', 'reason': 'policy closing'})
                self._inflight['trace_cancelled'] = True

    def start(self, cancel_event=None):
        try:
            with self._launch_lock:
                if self._state != 'new': raise RuntimeError('policy session already started')
                if cancel_event and cancel_event.is_set(): raise RuntimeError('policy initialize cancelled')
                self._state = 'starting'
                self.host = HostClient.get(self.host_socket, self.config['id'], expected=self.expected_host)
                from .deployment_profile import validate_host_bundle
                validate_host_bundle(self.policy_dir, getattr(self.host, 'hello_info', {}))
                if self.endpoint and self.host.instance_id != self.endpoint.host_instance_id:
                    raise RuntimeError('host restarted after readiness; stale endpoint')
                if self._reinitialize_enabled and not getattr(self.host, "reinitialize_policy", False):
                    raise RuntimeError("policy host lacks reinitialize_policy capability; upgrade rc-policy-sdk")
                self._reinitialize_enabled = self._reinitialize_enabled or getattr(self.host, 'connector_switch_v1', False)
                self.host.register(self)
                self.host.preflight(self.config['id'], timeout=min(10, self.init_timeout_s))
                self._submitted_load = True
                global_descriptor = self.global_state.attach_session(self) if self.global_state is not None else None
                loaded = self.host.request('load', timeout=min(10, self.init_timeout_s),
                    session_id=self.session_id, policy_id=self.config['id'],
                    timeouts=dict(initialize=self.init_timeout_s,inference=self.inference_timeout_s,release=self.release_timeout_s),
                    event=dict(type='initialize',config=self.config,config_version=self.config_version,
                               tui_command_effects_v2=list(COMMAND_EFFECTS), runtime_tools=list(RUNTIME_TOOLS),
                               global_state=global_descriptor, context_id=self.context_id,
                               policy_events_v1=getattr(self.host, 'policy_events_v1', False),
                               table_output_v1=getattr(self.host, 'table_output_v1', False),
                               configure=getattr(self.host, 'configure', False),
                               resume_context_v1=True,
                               connector_switch_v1=getattr(self.host, 'connector_switch_v1', False)))
                self.runtime_id, self._pid = loaded['runtime_id'], loaded['pid']
            deadline = time.monotonic() + self.init_timeout_s
            with self._condition:
                while not self._ready:
                    self._check_wait(deadline, cancel_event, 'initialize')
                    self._condition.wait(.02)
                self._check_wait(deadline, cancel_event, 'initialize')
                self._state = 'running'
            self._log(f'policy ready host={self.config["id"]} runtime={self.runtime_id} pid={self.pid}')
        except BaseException:
            if self.endpoint is None:
                self.close()
            raise

    @property
    def has_command_results(self): return bool(self._command_responses)

    def _enqueue_monitor(self, event):
        return self.host.enqueue_monitor(dict(type="dispatch", runtime_id=self.runtime_id, session_id=self.session_id, event=event))

    def _enqueue(self, event):
        packet = dict(type='dispatch', runtime_id=self.runtime_id, session_id=self.session_id, event=event)
        if event['type'] in ('infer','observe','update_config','reset_context', 'configure_prepare', 'configure_apply', 'configure_commit', 'configure_abort'):
            packet['operation_timeout_s'] = self.inference_timeout_s
        if event['type'] in ('reinit_validate', 'reinit_release', 'reinit_initialize'):
            packet['operation_timeout_s'] = (self.release_timeout_s if event['type'] == 'reinit_release' else self.init_timeout_s if event['type'] == 'reinit_initialize' else self.inference_timeout_s)
        if event['type'] == 'policy_command': packet['command_timeout'] = self.command_specs[event['name']]['timeout_s']
        self.host.enqueue(packet)

    @property
    def next_result_deadline(self):
        with self._condition:
            if self._inflight and not self._inflight.get('timed_out'):
                return self._inflight['deadline']
            return None

    def _notify_ready(self, perf=None):
        # Only set an Event: never acquire a parent/RC lock or execute control
        # work from the socket reader. The queue remains the source of truth.
        if self.ready_event is not None:
            if perf: perf.mark('rc.policy_ready_notified')
            self.ready_event.set()

    def _receive(self, packet):
        if packet['event'].get('type') == 'structured_event':
            self._structured_event(packet)
            return
        if packet['event'].get('type') == 'log':
            self._policy_log_packet(packet)
            return
        perf = trace(packet['event'], 'rc.policy_receive')
        ready = False
        lock_started = time.monotonic_ns() if perf else 0
        with self._condition:
            if perf: perf.mark('rc.policy_lock', wait_ns=time.monotonic_ns()-lock_started)
            if self.runtime_id is not None and packet['runtime_id'] != self.runtime_id:
                if packet['event'].get('type') in ('result', 'error') and 'request_id' in packet['event']:
                    self._trace('stale', packet['event'], runtime_id=packet['runtime_id'], discarded=True, reason='runtime_id')
                return
            self.runtime_id = packet['runtime_id']
            message = packet['event']; kind = message['type']
            if kind == 'ready':
                if message.get('policy_api_version') != 2:
                    self._record_failure('policy worker requires class API v2'); return
                self.supports_table_output = message.get('table_output_v1') is True and getattr(self.host, 'table_output_v1', False)
                self.supports_connector_switch = message.get('connector_switch_v1') is True and getattr(self.host, 'connector_switch_v1', False)
                if message.get('global_state_version') not in (None, 1):
                    self._record_failure('incompatible global state protocol'); return
                self.supports_monitor = message.get('monitor') is True
                self.supports_observe = message.get('observe') is True
                self.runtime_tools = runtime_tools(message.get('runtime_tools', []))
                mode = self.config.get('execution', {}).get('control_mode', 'qpos')
                if mode not in message.get('action_modes', ['qpos']):
                    self._record_failure('policy SDK does not support ' + mode); return
                self.supports_commands = message.get('tui_commands', False)
                self.supports_resume_context = message.get('resume_context_v1') is True
                self.supports_configure = message.get('configure') is True and getattr(self.host, 'configure', False)
                if self.supports_configure and (message.get('context_id') != self.context_id or
                        type(message.get('config_version')) is not int or message['config_version'] != self.config_version):
                    self._record_failure('stale configure capability acknowledgement'); return
                self._reinitialize_enabled = self._reinitialize_enabled or self.supports_configure
                if self.command_specs and not self.supports_commands:
                    self._record_failure('upgrade rc-policy-sdk: missing TUI commands'); return
                try:
                    check_command_effects(self.command_specs, message)
                    self.config_export = validate_export(message.get('config_export'), self.config)
                except ValueError as exc:
                    self._record_failure(str(exc)); return
                self._ready = True
            elif kind == 'capabilities': self.supports_observe = message.get('observe', False)
            elif kind in ('observed','observation_error'):
                if self._observation and all(message.get(k) == v for k, v in self._observation.items()):
                    self._observation_responses.append(message)
                    self._observation = None
                    ready = True
            elif kind in ('monitor_result', 'monitor_error'):
                self._receive_monitor(message)
            elif kind.startswith('command_'): self._receive_command(message)
            elif kind == 'ack' or (kind == 'error' and message.get('operation_id') is not None):
                self._acks[message['operation_id']] = message
            elif kind in ('result','error') and 'request_id' in message:
                if self._inflight and all(message.get(k) == self._inflight[k] for k in ('request_id','generation','config_version')):
                    late = self._inflight.get('timed_out') or self._inflight.get('trace_cancelled')
                    if perf: perf.mark('rc.result_trace_begin')
                    self._trace('late' if late else kind, message, discarded=bool(late))
                    if perf: perf.mark('rc.result_trace_end')
                    if not self._inflight.get('timed_out'):
                        if kind == 'result':
                            controls = control_requests(message.get('control_requests', []))
                            if controls and controls[0]['type'] not in self.runtime_tools:
                                raise ValueError('control_requests requires negotiated runtime_tools ' + controls[0]['type'])
                        self._responses.append(message)
                        ready = True
                        if perf: perf.mark('rc.result_available', instance_id=self.config['id'])
                    self._inflight = None
                else:
                    self._trace('stale', message, discarded=True, reason='inference_identity')
            elif kind in ('fatal','error'): self._record_failure(message.get('error','policy failed'))
            elif kind == 'closed':
                self.release_error = message.get('release_error')
                self._forced |= bool(self.release_error)
                # Callback completion is not runtime-tree exit proof.
                self._ready = False
            elif kind == 'global_state_request':
                if self.global_state is not None:
                    self.global_state.receive(self, message, self._enqueue)
                else:
                    self._enqueue(dict(type='global_state_ack', rpc_id=message.get('rpc_id'), error='global state unavailable'))
            elif kind == 'resource':
                try:
                    if self.resources is None: raise RuntimeError('external resources unavailable')
                    result = self.resources.handle(self, message)
                    ack = dict(type='resource_ack',rpc_id=message['rpc_id'],result=result)
                except Exception as exc: ack = dict(type='resource_ack',rpc_id=message['rpc_id'],error=str(exc))
                self._enqueue(ack)
            self._condition.notify_all()

        if ready: self._notify_ready(perf)
        if perf and self.on_performance is not None:
            perf.mark('rc.policy_receive_complete')
            self._performance_event('policy.receive', perf, message, outcome=kind)

    def _confirm_closed(self, proof):
        with self._condition:
            if proof.get('runtime_id') != self.runtime_id and self.runtime_id is not None: return
            if proof.get('cleanup_confirmed') is not True: return
            self.cleanup_confirmed = True
            self._forced |= proof.get('forced', False)
            self.release_error = self.release_error or proof.get('error')
            self._record_failure(self.release_error or 'policy runtime stopped')
            self._condition.notify_all()

    def close_group(self, members, *, deadline=None):
        if deadline is None:
            deadline = time.monotonic() + self.release_timeout_s + 6
        with deadline_lock(self._close_lock, deadline), deadline_lock(self._launch_lock, deadline):
            for member in members:
                member._trace_close()
            if self.cleanup_confirmed:
                self._state = 'closed'
                if self.host and all(p.cleanup_confirmed or not p._submitted_load for p in self.host.members.values()):
                    self.host.disconnect(deadline=deadline)
                return self._forced
            if not self._submitted_load:
                self.cleanup_confirmed = True; self._state = 'closed'; return self._forced
            self._state = 'closing'
            try:
                self._forced |= self.host.stop_group(self.runtime_id,
                    [p.session_id for p in members], self.release_timeout_s, deadline=deadline)
                if not self.cleanup_confirmed: raise RuntimeError('runtime cleanup unconfirmed')
                self._state = 'closed'
                return self._forced
            except Exception:
                self._state = 'cleanup_failed'
                raise

    def close(self, *, deadline=None): return self.close_group([self], deadline=deadline)

    def accept_exit_proof(self, proof, *, deadline=None):
        endpoint = self.endpoint
        if (endpoint is None or proof.authority is not self.exit_authority or not proof.removed or
                any(getattr(proof, key) != getattr(endpoint, key) for key in
                    ('deployment_id', 'daemon_id', 'policy_id', 'run_id', 'generation', 'container_id', 'host_instance_id'))):
            raise ValueError('untrusted or stale container exit proof')
        if self.host:
            self.host.disconnect(deadline=deadline)
        self._confirm_closed(dict(runtime_id=self.runtime_id, cleanup_confirmed=True, forced=proof.forced))
        self._state = 'closed'


    def _record_failure(self, error):
        if self.global_state is not None:
            self.global_state.revoke(self)
        with self._condition:
            if self._state not in ("closing", "closed"):
                self._failure = error
                if self._inflight:
                    if not self._inflight.get("timed_out"):
                        response = {"type": "error", **{key: self._inflight[key] for key in ("request_id", "generation", "config_version")}, "error": error}
                        if not self._inflight.get('trace_cancelled'):
                            self._trace('timeout' if error in ('policy infer timeout', 'policy inference timeout') else 'error', response)
                        self._responses.append(response)
                    self._inflight = None
            self._condition.notify_all()
        self._notify_ready()

    def _check_wait(self, deadline, cancel_event, operation):
        with self._condition:
            if cancel_event and cancel_event.is_set():
                raise RuntimeError(f"policy {operation} cancelled")
            if self._state in ("closing", "closed", "cleanup_failed"):
                raise RuntimeError(f"policy {operation} cancelled by close")
            if self._failure:
                raise RuntimeError(self._failure)
            if time.monotonic() >= deadline:
                raise TimeoutError(f"policy {operation} timeout")

    def submit(self, request):
        from rc_policy_sdk.actions import normalize_actions
        if not isinstance(request, dict) or any(key not in request for key in ("request_id", "generation", "config_version", "state", "action_chunk", "images")):
            raise ValueError("inference request is missing required fields")
        if any(type(request[key]) is not int or request[key] < 0 for key in ("request_id", "generation", "config_version")):
            raise ValueError("inference identity must contain nonnegative integers")
        if not isinstance(request["state"], dict) or not isinstance(request["images"], dict):
            raise ValueError("inference state/chunk/images have invalid types")
        mode = self.config.get("execution", {}).get("control_mode", "qpos")
        chunk = normalize_actions(request["action_chunk"], mode, allow_empty=True)
        request = {**request, "action_chunk": chunk.payload(mode)}
        with self._condition:
            if not self.runnable:
                raise RuntimeError(self._failure or "policy process is not ready")
            if self._inflight is not None or self._pending_operation or self._reinitializing or self._configure_fenced:
                raise RuntimeError("policy already has an operation in flight")
            if request["config_version"] != self.config_version:
                raise ValueError("inference config version differs from supervisor")
            perf = trace(request, 'rc.policy_submit', instance_id=self.config['id'],
                         request_id=request['request_id'], config_version=self.config_version)
            self._enqueue({**request, "type": "infer"})
            self._inflight = {key: request[key] for key in ("request_id", "generation", "config_version")}
            self._inflight["deadline"] = time.monotonic() + self.inference_timeout_s
            if self.on_trace is not None:
                self._trace_requests[self._trace_key(request)] = _inference_trace_context(request)
                while len(self._trace_requests) > 256:
                    self._trace_requests.popitem(last=False)
                self._trace('start', {**request, 'type': 'infer'})
            if perf: perf.mark('rc.policy_submit_complete')
        if perf and self.on_performance is not None:
            self._performance_event('policy.submit', perf, request)

    def observe(self, request):
        with self._condition:
            if not self.runnable or self._pending_operation or self._reinitializing or self._configure_fenced or self._observation is not None:
                return False
            self._enqueue({**request, 'type':'observe'})
            self._observation = {k:request[k] for k in ('request_id', 'generation', 'config_version')}
            return True

    def poll_observation(self):
        with self._condition:
            if self._observation_responses:
                return self._observation_responses.popleft()
            return None

    def poll(self):
        with self._condition:
            if self._responses:
                return self._responses.popleft()
            if self._inflight and not self._inflight.get("timed_out") and time.monotonic() >= self._inflight["deadline"]:
                self._inflight["timed_out"] = True
                response = {"type": "error", **{key: self._inflight[key] for key in ("request_id", "generation", "config_version")}, "error": "policy inference timeout"}
                self._trace('timeout', response)
                return response
            return None

    def poll_reader_result(self):
        """Drain actual replies during replacement without synthesizing a timeout."""
        with self._condition:
            return self._responses.popleft() if self._responses else None

    def submit_monitor(self, epoch):
        with self._condition:
            if self._configure_fenced or not self.runnable:
                return False
            return super().submit_monitor(epoch)

    def complete_path(self, selector, prefix, timeout=1):
        """Read metadata-declared container paths without entering worker lanes."""
        from rc_policy_sdk.path_completion import path_error
        if not self._path_completion_lock.acquire(blocking=False):
            return path_error('path completion busy; retry the latest input')
        try:
            if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
                return path_error('invalid path completion timeout')
            with self._condition:
                host = self.host
                if host is None or not getattr(host, 'list_paths', False) or self.cleanup_confirmed:
                    return path_error('policy host does not support path completion')
                identity = dict(host_id=self.config['id'], host_instance_id=host.instance_id,
                                runtime_id=self.runtime_id, session_id=self.session_id,
                                context_id=self.context_id, config_version=self.config_version)
            reply = host.request('list_paths', timeout=min(timeout, 1.), **identity, selector=selector, prefix=prefix)
            with self._condition:
                current = dict(host_id=self.config['id'], host_instance_id=host.instance_id,
                               runtime_id=self.runtime_id, session_id=self.session_id,
                               context_id=self.context_id, config_version=self.config_version)
                if (self.host is not host or self.cleanup_confirmed or current != identity or type(reply) is not dict
                        or any(reply.get(key) != value for key, value in identity.items())):
                    return path_error('stale path completion result')
            if (type(reply.get('items')) is not list or len(reply['items']) > 200 or type(reply.get('truncated')) is not bool
                    or reply.get('error') is not None and type(reply['error']) is not str):
                return path_error('invalid path completion response')
            for item in reply['items']:
                if (type(item) is not dict or type(item.get('text')) is not str or type(item.get('name')) is not str
                        or item.get('kind') not in ('file', 'directory')):
                    return path_error('invalid path completion candidate')
            return {key: reply[key] for key in ('items', 'truncated', 'error')}
        except (OSError, RuntimeError, ValueError, TypeError) as exc:
            return path_error(exc)
        finally:
            self._path_completion_lock.release()

    def mark_config_failed(self):
        """Permanently fence uncertain configuration without I/O or replacement."""
        with self._condition:
            self._configure_failed = self._configure_fenced = True
            self._commands_blocked = True
            self._condition.notify_all()

    def _configure_operation(self, kind, extras, cancel):
        """Keep all callback lanes fenced until explicit publish and resume."""
        with self._operation_lock:
            with self._condition:
                if self._configure_failed or not self.runnable:
                    raise RuntimeError(self._failure or 'configure requires a cold policy retry')
                if self._inflight is not None or self._observation is not None:
                    raise RuntimeError('configure requires inference and observation completion')
                self._check_wait(time.monotonic() + self.inference_timeout_s, cancel, kind)
                self.stop_commands()
                self._configure_fenced = True
                self._pending_operation = True
                self._operation_number += 1
                operation_id = self._operation_number
                identity = dict(config_version=self.config_version, context_id=self.context_id)
            try:
                self._enqueue(dict(type=kind, operation_id=operation_id, **identity, **extras))
                deadline = time.monotonic() + self.inference_timeout_s
                with self._condition:
                    while True:
                        self._check_wait(deadline, cancel, kind)
                        if operation_id in self._acks:
                            reply = self._acks.pop(operation_id)
                            expected_version = (identity['config_version'] if reply.get('type') == 'error'
                                                else extras.get('new_config_version', identity['config_version']))
                            if (reply.get('context_id') != identity['context_id'] or
                                    type(reply.get('config_version')) is not int or reply['config_version'] != expected_version):
                                raise RuntimeError('stale configure acknowledgement')
                            if reply.get('type') == 'error':
                                if kind == 'configure_prepare' and reply.get('error_type') == 'candidate_rejected':
                                    raise CandidateRejected(reply.get('error', 'configure candidate rejected'))
                                raise RuntimeError(reply.get('error', 'configure operation failed'))
                            if reply.get('type') != 'ack':
                                raise RuntimeError('invalid configure acknowledgement')
                            return reply
                        self._condition.wait(.05)
            except CandidateRejected:
                raise
            except BaseException:
                # A missing ACK cannot establish whether user code or apply ran.
                self.mark_config_failed()
                raise
            finally:
                with self._condition:
                    self._pending_operation = False

    def prepare_config(self, key, value, cancel=None):
        with self._condition:
            if not self.supports_configure:
                raise CandidateRejected('policy SDK/module does not support configure')
            if self._configure_fenced:
                raise RuntimeError('configure transaction already in progress')
            if type(key) is not str or not key or type(value) is not str:
                raise ValueError('configure requires a key and raw text value')
        reply = self._configure_operation('configure_prepare', dict(key=key, value=value), cancel)
        try:
            candidate, action = reply['config'], reply['action']
            validate_candidate(self.config, candidate, action)
            from rc_policy_sdk.catalog import validate_runtime_policy
            validate_runtime_policy(candidate, self.policy_dir.name, self.config['id'])
            with self._condition:
                self._configure_prepared = (copy.deepcopy(candidate), action)
            return dict(config=copy.deepcopy(candidate), action=action)
        except BaseException:
            self.mark_config_failed()
            raise

    def apply_config(self, config, next_version, action, cancel=None):
        with self._condition:
            if (self._configure_prepared is None or not same_config(self._configure_prepared[0], config)
                    or self._configure_prepared[1] != action or action == 'reinitialize'
                    or self._configure_applied_version is not None or type(next_version) is not int
                    or next_version <= self.config_version):
                raise ValueError('invalid prepared configure application')
            self._log_pending_version = next_version
        self._configure_operation('configure_apply', dict(config=config, action=action, new_config_version=next_version), cancel)
        with self._condition:
            self._configure_applied_version = next_version

    def commit_config(self, config, version, cancel=None):
        """Confirm worker commit; publication remains a separate non-I/O step."""
        with self._condition:
            if (self._configure_prepared is None or not same_config(self._configure_prepared[0], config)
                    or self._configure_applied_version != version):
                raise ValueError('configure commit differs from applied candidate')
        response = self._configure_operation('configure_commit', dict(new_config_version=version), cancel)
        with self._condition:
            self._configure_export = validate_export(response.get('config_export'), config)
            self._configure_committed = True

    def publish_config(self, config, version):
        """Publish under the controller's final generation guard, without I/O."""
        with self._condition:
            if (self._configure_failed or not self._configure_committed or self._configure_prepared is None
                    or not same_config(self._configure_prepared[0], config) or self._configure_applied_version != version):
                raise RuntimeError('configure commit is not confirmed')
            apply_candidate(self.config, config)
            self.config_export = self._configure_export
            self._configure_export = None
            self.config_version = version
            self._log_pending_version = None
            self._configure_prepared = None
            self._configure_applied_version = None
            self._configure_fenced = self._configure_committed = False
            self._monitor_pending = self._monitor_response = None

    def abort_config(self, cancel=None):
        with self._condition:
            if self._configure_failed or self._configure_applied_version is not None:
                raise RuntimeError('configure state is uncertain or applied; cold retry required')
            if not self._configure_fenced:
                return
        self._configure_operation('configure_abort', {}, cancel)
        with self._condition:
            self._configure_prepared = None
            self._configure_fenced = False

    def _operation(self, kind, extras, cancel_event):
        with self._operation_lock:
            with self._condition:
                if self._configure_fenced:
                    raise RuntimeError('configure transaction blocks legacy lifecycle operations')
                if not self.runnable:
                    raise RuntimeError(self._failure or "policy process is not ready")
                if self._inflight is not None:
                    raise RuntimeError("cannot update/reset while inference is in flight")
                if kind == "update_config":
                    prepare_patch(self.config, extras["patch"])
                    if type(extras["config_version"]) is not int or extras["config_version"] <= self.config_version:
                        raise ValueError("config version must increase")
                    self._log_pending_version = extras['config_version']
                self.stop_commands()
                self._operation_number += 1
                operation_id = self._operation_number
                self._enqueue({"type": kind, "operation_id": operation_id, **extras})
                self._pending_operation = True
            try:
                deadline = time.monotonic() + self.inference_timeout_s
                while True:
                    with self._condition:
                        self._check_wait(deadline, cancel_event, kind)
                        if operation_id in self._acks:
                            response = self._acks.pop(operation_id)
                            if response["type"] == "error":
                                raise RuntimeError(response["error"])
                            if kind == "update_config":
                                if (type(response.get('config_version')) is not int
                                        or response['config_version'] != extras['config_version']):
                                    raise RuntimeError('hot config acknowledgement version mismatch')
                                apply_patch(self.config, extras["patch"])
                                self.config_export = validate_export(response.get('config_export'), self.config)
                                self.config_version = extras["config_version"]
                                self._log_pending_version = None
                            self._commands_blocked = False
                            return
                        self._condition.wait(.05)
            except (TimeoutError, RuntimeError):
                # Unknown acknowledgment state cannot be followed by another call.
                self.close()
                raise
            finally:
                with self._condition:
                    self._pending_operation = False

    def _reinitialize_operation(self, kind, extras, cancel_event, timeout, *, stop=None):
        changing_context = kind != 'reinit_validate'
        with self._operation_lock:
            with self._condition:
                if self._configure_failed:
                    raise RuntimeError('configure state is uncertain; cold retry required')
                if not self._reinitialize_enabled or self._state != 'running' or self._failure:
                    raise RuntimeError(self._failure or 'policy reinitialization unavailable')
                if changing_context and self._inflight is not None:
                    raise RuntimeError('inference still in flight')
                self._check_wait(time.monotonic() + timeout, cancel_event, kind)
                if stop is not None and stop.is_set():
                    raise RuntimeError('policy reinitialization interrupted by shutdown')
                self.stop_commands()
                self._operation_number += 1
                operation_id = self._operation_number
                # Pure validation may queue beside the last infer of a running chain.
                # The SDK serializes both, and validation only sees a copy of the candidate.
                self._pending_operation = changing_context
                try:
                    self._enqueue(dict(type=kind, operation_id=operation_id, **extras))
                    if kind == 'reinit_release':
                        self.release_dispatched = True
                        self._reinitializing = True
                        self.supports_monitor = False
                        self.supports_observe = False
                except BaseException:
                    self._pending_operation = False
                    raise
            try:
                deadline = time.monotonic() + timeout
                with self._condition:
                    while True:
                        if stop is not None and stop.is_set():
                            raise RuntimeError('policy reinitialization interrupted by shutdown')
                        self._check_wait(deadline, None if kind == 'reinit_release' else cancel_event, kind)
                        if operation_id in self._acks:
                            response = self._acks.pop(operation_id)
                            if (response.get('config_version') != extras['config_version'] or
                                    response.get('context_id') != extras['context_id']):
                                raise RuntimeError('stale reinitialization acknowledgement')
                            if response.get('type') == 'error':
                                if kind == 'reinit_validate' and response.get('error_type') == 'candidate_rejected':
                                    raise CandidateRejected(response.get('error', 'candidate rejected'))
                                raise RuntimeError(response.get('error', 'policy reinitialization failed'))
                            if response.get('type') != 'ack':
                                raise RuntimeError('invalid reinitialization acknowledgement')
                            return response
                        self._condition.wait(.05)
            finally:
                with self._condition:
                    self._pending_operation = False

    def validate_reinitialize(self, candidate_runtime_config, next_version, cancel=None):
        if type(next_version) is not int or next_version <= self.config_version:
            raise ValueError('config version must increase')
        return self._reinitialize_operation('reinit_validate', dict(config=candidate_runtime_config,
            config_version=self.config_version, context_id=self.context_id, new_config_version=next_version),
            cancel, self.inference_timeout_s)

    def release_context(self, cancel=None, *, stop=None):
        self.release_dispatched = False
        self._release_confirmed = False
        try:
            response = self._reinitialize_operation('reinit_release', dict(config_version=self.config_version,
                context_id=self.context_id), cancel, self.release_timeout_s, stop=stop)
            self._release_confirmed = True
            return response
        finally:
            if self.release_dispatched:
                if stop is not None and stop.is_set() and not self._release_confirmed:
                    with self._condition:
                        self._context_enabled = False
                else:
                    self.revoke_context()

    def initialize_context(self, candidate_runtime_config, next_version, cancel=None):
        if not self._release_confirmed:
            raise RuntimeError('successful release is required before initialization')
        self._release_confirmed = False
        if self.global_state is not None:
            self.global_state.revoke(self)
        self.context_id = uuid.uuid4().hex
        self._log_pending_version = next_version
        self._context_enabled = True
        try:
            descriptor = self.global_state.attach_session(self) if self.global_state is not None else None
            response = self._reinitialize_operation('reinit_initialize', dict(config=candidate_runtime_config,
                config_version=next_version, context_id=self.context_id, global_state=descriptor),
                cancel, self.init_timeout_s)
            if type(response.get('observe')) is not bool or type(response.get('monitor')) is not bool:
                raise RuntimeError('invalid reinitialization capabilities')
            return {'observe': response['observe'], 'monitor': response['monitor'],
                    'config_export': validate_export(response.get('config_export'), candidate_runtime_config)}
        except BaseException:
            self.revoke_context()
            raise

    def revoke_context(self):
        with self._condition:
            self._context_enabled = False
            if self.global_state is not None:
                self.global_state.revoke(self)

    def commit_reinitialize(self, config, version, flags):
        with self._condition:
            if self._configure_failed:
                raise RuntimeError('configure state is uncertain; cold retry required')
            self.config = config
            self.config_version = version
            self._log_pending_version = None
            self.command_specs = command_specs(config)
            self.supports_observe = flags['observe']
            self.supports_monitor = flags['monitor']
            self.config_export = flags.get('config_export')
            self._reinitializing = False
            self._configure_prepared = None
            self._configure_applied_version = None
            self._configure_fenced = self._configure_failed = self._configure_committed = False
            self._monitor_pending = self._monitor_response = None

    def submit_command(self, identity, name, args):
        with self._condition:
            if (not self.runnable or self._pending_operation
                    or self._commands_blocked or self._command_fatal):
                raise RuntimeError("busy: policy is not accepting commands")
            if not self.supports_commands or name not in self.command_specs:
                raise ValueError("policy SDK/manifest does not support this command")
            validate_arguments(args, self.command_specs[name])
            if identity in self._command_calls or len(self._command_calls) >= 256:
                raise RuntimeError("duplicate command or full command queue")
            self._enqueue({"type": "policy_command", "command_id": identity, "name": name,
                           "args": args, "config_version": self.config_version})
            self._command_calls[identity] = {"timeout": self.command_specs[name]["timeout_s"],
                                             "version": self.config_version, "deadline": None}

    def stop_commands(self):
        with self._condition:
            self._commands_blocked = True
            if self._state == "running" and self.supports_commands and not self._failure and not self.cleanup_confirmed:
                try:
                    self._enqueue({"type": "command_gate"})
                except RuntimeError as exc:
                    self._record_failure(str(exc))

    def resume_commands(self):
        """Undo a gate only when no context-changing operation was launched."""
        with self._condition:
            if (self._state != "running" or self._failure or self._pending_operation
                    or self._command_fatal or self._reinitializing or self._configure_fenced or not self.runnable):
                return False
            if self.supports_commands:
                self._enqueue({"type": "command_resume"})
            self._commands_blocked = False
            return True

    def _receive_command(self, message):
        identity = message.get("command_id")
        call = self._command_calls.get(identity)
        if call is None or message.get("config_version") != call["version"]:
            return
        kind = message["type"]
        if kind == "command_started":
            if call["timeout"] != -1:
                call["deadline"] = message["started_at"] + call["timeout"]
        elif kind in ("command_result", "command_error", "command_cancelled"):
            deadline = call["deadline"]
            if deadline is not None and message.get("finished_at", time.monotonic()) > deadline:
                message = {"command_id": identity, 'config_version': call['version'],
                           "type": "command_timeout", "error": "policy command timeout"}
                self._command_fatal = True
            self._command_calls.pop(identity, None)
        else:
            raise ValueError(f"unexpected command response: {kind}")
        if message['type'] == 'command_result' and 'table_document' in message:
            message = {**message, 'table_log_context': {
                'instance_id': self.config['id'], 'source_id': self.policy_dir.name,
                'runtime_id': self.runtime_id, 'session_id': self.session_id,
                'context_id': self.context_id, 'config_version': message['config_version']}}
        self._command_responses.append(message)

    def poll_command(self):
        with self._condition:
            for identity, call in list(self._command_calls.items()):
                if call["deadline"] is not None and time.monotonic() >= call["deadline"]:
                    self._command_calls.pop(identity)
                    self._command_fatal = True
                    self._command_responses.append({"type": "command_timeout", "command_id": identity,
                                                    "error": "policy command timeout"})
            if self._command_calls and self._state == "running" and (self._failure or not self.runnable):
                identity = next(iter(self._command_calls))
                self._command_calls.clear()
                self._command_fatal = True
                self._command_responses.append({"type": "command_error", "command_id": identity,
                                                "fatal": True, "error": self._failure or "policy worker exited"})
            if self._command_responses:
                return self._command_responses.popleft()
            return None

    def update_config(self, patch, version, cancel_event=None):
        self._operation("update_config", {"patch": patch, "config_version": version}, cancel_event)

    def reset_context(self, cancel_event=None):
        self._operation("reset_context", {}, cancel_event)

    def resume_context(self, cancel_event=None):
        self._operation('reset_context', {'resume': True} if self.supports_resume_context else {}, cancel_event)

    def reset_motion_context(self, cancel_event=None):
        if self.supports_resume_context:
            self.reset_context(cancel_event=cancel_event)
