"""Publication accounting owned exclusively by the RC control thread."""
import copy
from dataclasses import dataclass
import time

from rc_connector_sdk.actions import ARMS, valid_rejection

from .connector import ConnectorUnavailable


@dataclass(frozen=True, slots=True)
class _PublicationOwner:
    kind: str
    operation_id: str | None = None
    step: int | None = None


class ConnectorControl:
    def _publication_owner(self):
        # A manual step can finish with periodic sends still in the FIFO.
        # The next step, or even the next operation, can share both epochs.
        if self.direct.active or self.direct.pending:
            identity = self.direct.active['identity'] if self.direct.active else self.direct.pending[0][0]
            return _PublicationOwner('direct', identity, self.direct.batches[identity]['completed_steps'])
        if self._motion is not None:
            return _PublicationOwner('motion', self._motion.get('public_id'))
        if self._policy_wait and self._policy_wait['phase'] == 'running':
            return _PublicationOwner('policy', self._policy_wait['operation_id'])
        job = self._operation
        # A scheduling-only edit temporarily displays "reloading" while the
        # original action timeline and its outstanding reservations stay live.
        if self._state == 'running' or (job and job.get('scheduling_only') and job.get('prior_state') == 'running'):
            return _PublicationOwner('policy')
        if job and job['kind'] in ('reset_context', 'switch', 'reload_member', 'configure',
                                    'connector_switch', 'connector_member_retry'):
            return _PublicationOwner(job['kind'], job.get('public_id'))
        return _PublicationOwner('hold')

    def _register_publication(self, identity, targets, attempt, is_hold=False):
        if hasattr(self.robot, 'bind_attempt'): self.robot.bind_attempt(identity, attempt)
        self._last_submission = identity
        self._publications[identity] = {'targets': copy.deepcopy(targets), 'attempt': attempt,
            'connector_generation': self.robot.generation, 'control_epoch': self._control_epoch,
            'owner': self._publication_owner(),
            'generation': self.buffer.generation, 'hold': is_hold}

    def _reject_target(self, response, pending):
        if self._rejection_drain is not None:
            # The first rejection already fenced all outstanding sends. Their
            # watermarks still count, but they cannot replace its cause or
            # change whether a measured hold may resume after fresh feedback.
            self._track_watermarks(response)
            return
        detail = response['rejection']
        arm = detail['arm']
        error = response['error']
        owner = pending['owner']
        current = (pending['control_epoch'] == self._control_epoch
                   and pending['generation'] == self.buffer.generation
                   and owner == self._publication_owner())
        self._last_rejection = dict(detail, request_id=response['id'], error=error,
                                    mode=pending['targets'][arm]['mode'], generation=pending['connector_generation'],
                                    control_epoch=pending['control_epoch'], buffer_generation=pending['generation'],
                                    operation_id=owner.operation_id, source=owner.kind, stale=not current)
        if not current:
            return
        timeout = (getattr(self.robot, 'config', None) or {}).get('feedback_timeout_s', 2)
        self._rejection_drain = dict(deadline=time.monotonic() + timeout, boundary=None, hold=pending['hold'])
        if owner.kind == 'direct':
            self.direct.reject(error)
        self._cancel_direct(f"cancelled after target {response['id']} was rejected")
        self._interrupt_motion('failed', error)
        if owner.kind == 'reset_context':
            self._operation['cancel'].set()
        self._pause(cancel_wait=False)
        wait = self._policy_wait
        if wait and owner.operation_id in (wait['operation_id'], wait['handoff_operation_id']):
            self._fail_policy_wait(error)
        self._published_targets.clear()
        self._hold = self._hold_name = None
        self._emit(f"目标 {response['id']} 被拒绝 ({arm}, {detail['code']})：{error}", 'warning')
        self._track_watermarks(response)

    def _track_watermarks(self, response):
        for arm, seq in response.get('feedback_watermarks', {}).items():
            if arm in ARMS and type(seq) is int:
                self._rejection_drain[arm] = max(seq, self._rejection_drain.get(arm, 0))

    def _drain_rejection(self):
        drain = self._rejection_drain
        if drain is None or not self._connected or self._stop.is_set():
            return
        if time.monotonic() >= drain['deadline']:
            raise ConnectorUnavailable('target rejection: receipts or fresh feedback timed out')
        if self._publications:
            return
        state = self.robot.read_state()
        seq = state['sequences']
        if drain['boundary'] is None:
            # Always observe another sample after draining, even without watermarks.
            drain['boundary'] = {a: max(seq[a], drain.get(a, 0)) for a in ARMS}
        elif all(seq[a] > drain['boundary'][a] for a in ARMS):
            self.limiter.reset(state['qpos'])
            self.direct.targets.clear()
            self._published_targets.clear()
            self._hold = None if drain['hold'] else self.limiter.previous.copy()
            self._rejection_drain = None

    def _collect_publications(self):
        if not getattr(self.robot, 'asynchronous', False): return False
        failure = None
        target_published = False
        confirmed_binding = False
        for response in self.robot.poll_results():
            pending = self._publications.pop(response['id'], None)
            if pending is None: continue
            self._recorder.event('control', {'event': 'control.receipt', 'attempt_id': pending['attempt'],
                **({'rejection':response['rejection']} if 'rejection' in response else {}),
                'connector_request_id': response['id'], 'success': response['success'],
                'arms': response.get('arms'), 'error': response.get('error')}, priority=True)
            if not self._connected or pending['connector_generation'] != self.robot.generation:
                continue
            if ('rejection' in response and getattr(self.robot, 'target_rejection_v1', False) is True
                    and valid_rejection(response, pending['targets'])):
                self._reject_target(response, pending)
                continue
            if not response['success']:
                for arm in pending['targets']: self._published_targets.pop(arm, None)
                self._publish_fault = True
                # Freeze this generation before processing later successes in
                # the same receipt batch. Already submitted commands still run.
                if pending['generation'] == self.buffer.generation:
                    self.buffer.invalidate()
                failure = response.get('error') or 'partial connector publication'
                continue
            if failure:
                # A genuine fault on this connection also fences later
                # successes belonging to a newer operation in this batch.
                continue
            if self._rejection_drain is not None:
                self._track_watermarks(response)
                continue
            self._published_targets.update(copy.deepcopy(pending['targets']))
            if pending['generation'] != self.buffer.generation or pending['control_epoch'] != self._control_epoch:
                continue
            confirmed_binding = True
            token = pending.get('buffer_token')
            if token is not None and self.buffer.confirm(token):
                target_published = True
            motion = pending.get('motion')
            if motion is not None and self._motion is motion:
                self._complete_motion(motion)
        if failure: raise ConnectorUnavailable(failure)
        if self._rejection_drain is not None:
            self._drain_rejection()
            return False
        if confirmed_binding and self._reconnect_unconfirmed and self._connector_phase == 'ready':
            self._reconnect_unconfirmed = False
            self._emit('connector 已恢复，已收到新连接的完整发布回执')
        return target_published

    def _interrupt_motion(self, status, error):
        motion, self._motion = self._motion, None
        if motion is None:
            return
        if 'switch' in motion:
            # The lifecycle thread owns the switch receipt and is waiting
            # for this reset before it may initialize a replacement worker.
            motion['switch']['error'] = error
            motion['switch']['complete'].set()
        else:
            self.operations.update(motion.get('public_id'), status, error=error)

    def _complete_motion(self, motion):
        self._motion = None
        self._hold_name = motion['source']
        self._state = 'paused'
        if 'switch' in motion:
            motion['switch']['complete'].set()
            return
        if motion.get('reset_policy_context') and getattr(self._worker, 'supports_resume_context', False):
            if self._operation is not None:
                self.operations.update(motion.get('public_id'), 'cancelled',
                                       reason='policy lifecycle superseded reset context cleanup')
                return
            self._operation_start('reset_context', wait_inflight=True, worker=self._worker,
                                  motion_reset=True, public_id=motion.get('public_id'),
                                  origin=motion.get('origin', 'tui'))
            return
        self._emit(f"到达 {motion['source']} 指令目标；等待 resume")
        self.operations.update(motion.get('public_id'), 'succeeded', result=self.status())
