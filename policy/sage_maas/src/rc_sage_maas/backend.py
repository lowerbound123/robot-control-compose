"""The standard maas-robot/1 session with the A2 observation/action contract."""
from time import monotonic
import uuid

from rc_internvla_maas.backend import CAMERAS, MaasBackend, MaasError
from rc_internvla_maas.codec import pack
from rc_internvla_maas.images import resize_rgb

from .contract import Contract, GRIPPERS, JOINTS


class EpisodeStopped(Exception):
    """A normal remote stop, reported to RC in the current inference callback."""


class SageBackend(MaasBackend):
    def _connection_query(self):
        return {key: self.service[key] for key in ('robot_id', 'embodiment')}

    def _robot_hello(self, hello):
        self.contract = Contract(hello, self.service)
        split = self.contract.layout == 'split'
        robot = dict(type='robot_hello', protocol=hello['protocol'], **self._connection_query(),
                     dof=len(JOINTS) if split else len(JOINTS) + len(GRIPPERS),
                     images=list(self.contract.sizes), state=hello['requires']['state'],
                     action_spaces=['joint_pos'], image_encodings=['raw'])
        if split:
            robot.update(field_dims={'gripper': len(GRIPPERS)}, action_fields=['gripper'])
        return robot

    def _pack_observation(self, qpos, images, instruction, seq, observed_at):
        with self._timings.measure('prepare'):
            state, frames = self.contract.observation(qpos, images)
            source_bytes = sum(frame.nbytes for frame in frames.values())
            with self._timings.measure('resize'):
                frames = {role: resize_rgb(frame, self.contract.sizes[role]) for role, frame in frames.items()}
        message = dict(type='obs', seq=seq, t=observed_at, episode_id=self._episode,
                       instruction=instruction, images=frames, state=state)
        image_bytes = sum(frame.nbytes for frame in frames.values())
        if self.contract.history:
            history = {}
            for name, sampler in self.contract.history.items():
                role = CAMERAS[name]
                stamp = self.contract.capture_time(images, name, observed_at)
                window = sampler.window(stamp, frames[role])
                history[role] = [
                    {'t': observed_at - (len(window) - 1 - i) / sampler.fps, 'image': frame}
                    for i, frame in enumerate(window)
                ]
                image_bytes += sum(frame.nbytes for frame in window)
            message['image_history'] = history
        with self._timings.measure('pack'):
            payload = pack(message)
        self._timings.set_values(last_source_image_bytes=source_bytes, last_request_bytes=len(payload),
                                 last_image_bytes=image_bytes)
        return payload

    def infer(self, qpos, images, instruction, timeout):
        observed_at = monotonic()
        seq = self._seq
        payload = self._pack_observation(qpos, images, instruction, seq, observed_at)
        self._seq += 1

        async def exchange():
            self._metrics.start()
            with self._timings.measure('send'):
                await self._ws.send(payload)
            reply = await self._receive(timed=True, allow_stop=True)
            if reply['type'] == 'stop':
                reason = self._redact(reply.get('reason') or 'gateway stopped this episode')
                await self._disconnect()
                return EpisodeStopped(reason)
            with self._timings.measure('validate'):
                actions = self.contract.actions(reply, seq, observed_at)
            if monotonic() - observed_at > timeout:
                raise TimeoutError('A2 prediction exceeded the inference deadline')
            return actions

        remaining = timeout - (monotonic() - observed_at)
        if remaining <= 0:
            raise MaasError('A2 observation preparation exceeded the inference deadline')
        result = self._call(exchange, remaining, prediction=True)
        if isinstance(result, EpisodeStopped):
            raise result
        return result

    def reset_episode(self):
        if self._ws is None:
            # The previous remote stop released the session.
            self.reset_context()
            return

        async def reset():
            await self._ws.send(pack(dict(type='reset', episode_id=self._episode)))
            if (await self._receive())['type'] != 'ok':
                raise MaasError('A2 reset was not acknowledged')
            self._episode = uuid.uuid4().hex

        self._call(reset, self.service['connect_timeout_s'])
        for sampler in self.contract.history.values():
            sampler.clear()
