"""Synchronous worker callback; only RC owns action execution and frame leases."""
from rc_policy_sdk import BasePolicy, PolicyCapabilities, PauseRequest
import copy
import base64
import io
import json
import time
import uuid

import numpy as np
from PIL import Image

from .actions import epos, make_chunk
from .configuration import configure_candidate, load_provider, validate_config
from .errors import ProviderError

CAMERAS = ('head', 'left_wrist', 'right_wrist')


def encode_images(images, params):
    encoded = {}
    for name in CAMERAS:
        if name not in images:
            raise ProviderError('缺少三路图像中的相机：' + name)
        frame = np.asarray(images[name])
        if (frame.dtype != np.uint8 or frame.ndim != 3 or frame.shape[2] != 3
                or min(frame.shape[:2]) < 1):
            raise ProviderError('相机图像必须是非空 RGB uint8：' + name)
        # Own pixels only inside this callback. Neither the provider nor context gets mmap views.
        with Image.fromarray(frame.copy()) as picture:
            picture.thumbnail((params['image_max_side'], params['image_max_side']), Image.Resampling.LANCZOS)
            with io.BytesIO() as stream:
                picture.save(stream, format='JPEG', quality=params['jpeg_quality'])
                encoded[name] = 'data:image/jpeg;base64,' + base64.b64encode(stream.getvalue()).decode('ascii')
    if sum(len(value) for value in encoded.values()) > 16 * 1024 * 1024:
        raise ProviderError('编码图像超过 16 MiB；请减小 image_max_side 或 jpeg_quality')
    return encoded


class DirectionPolicy(BasePolicy):
    capabilities = PolicyCapabilities(configure=True)

    def __init__(self, *, provider_factory=None, provider_settings=None):
        self._provider_factory = provider_factory
        self._settings_override = copy.deepcopy(provider_settings)
        self.provider = None
        self.closed = False

    def validate_config(self, candidate, *, policy_root):
        validate_config(candidate)
        if self._settings_override is None:
            load_provider(candidate['params'].get('provider_config_path'), policy_root)

    def initialize(self, config, *, services):
        super().initialize(config, services=services)
        self.params = validate_config(config)
        self._provider_settings = (copy.deepcopy(self._settings_override) if self._settings_override is not None
                                   else load_provider(config['params'].get('provider_config_path'), services.policy_root))
        factory = self._provider_factory
        if factory is None:
            from .providers import ProviderClient
            factory = ProviderClient
        self.provider = factory(self._provider_settings)

    def step(self, state, action_chunk, images, *, call):
        if self.closed:
            raise RuntimeError('llm_direction client is closed')
        from rc_policy_sdk.actions import normalize_actions
        remaining = normalize_actions(action_chunk, 'epos', allow_empty=True).actions
        if len(remaining) > self.params['request_when_remaining']:
            return self.make_result(action_chunk)
        anchor = remaining[-1].copy() if len(remaining) else epos(state['eef'])
        request_id, started = uuid.uuid4().hex, time.monotonic()
        metadata = {'provider': self._provider_settings['type'], 'model': self._provider_settings['model'],
                    'request_id': request_id}
        try:
            encoded = encode_images(images, self.params)
            decision = self.provider.decide(self.params['task'], self.params['prompt'], encoded)
            metadata.update(left=decision.left, right=decision.right, done=decision.done)
            if decision.done:
                return self.make_result(anchor[None, :], control=PauseRequest('llm_direction：LLM 判断任务已完成'))
            return self.make_result(np.concatenate((remaining, make_chunk(anchor, decision, self.params)), axis=0))
        except ProviderError as exc:
            metadata['error'] = str(exc)
            return self.make_result(anchor[None, :], control=PauseRequest('llm_direction：' + str(exc)))
        finally:
            metadata['elapsed_s'] = round(time.monotonic() - started, 3)
            print(json.dumps(metadata, ensure_ascii=False, allow_nan=False), flush=True)

    def reset(self):
        # Each decision uses current images and config; there is no conversation or action cache.
        pass

    def close(self):
        BasePolicy.close(self)
        if not self.closed:
            self.closed = True
            if self.provider is not None:
                self.provider.close()

    def configure(self, candidate, key, raw_value, callback):
        configure_candidate(candidate, key, raw_value, callback, policy_root=self.services.policy_root)

    def switch_provider(self, config_path):
        load_provider(config_path, self.services.policy_root)
        return {'params.provider_config_path': config_path}
