"""RC adapter for the public InternVLA-A1.5 action-only checkpoint implementation."""
from pathlib import Path

import numpy as np

from .statistics import read_action_stats


_CAMERA_KEYS = {'head': 'head', 'left_wrist': 'hand_left', 'right_wrist': 'hand_right'}
# The checkpoint reserves a seventh arm joint at columns 6 and 14.
_ACTION_COLUMNS = (*range(6), 7, *range(8, 14), 15)


class Qwen35Backend:
    def __init__(self, config):
        self.config = config['model'].copy()
        self.checkpoint = Path(self.config['checkpoint']).expanduser().resolve()
        workflow = self.config.get('workflow', 'single')
        if workflow not in ('single', 'two_stage'):
            raise ValueError('workflow must be single or two_stage')
        self._closed = False
        self.policy = None
        self.policy_config = None
        self.debug_tokenizer = None
        self.input_transforms = None
        self.unnormalize = None
        self.reset_context()

    @property
    def chunk_size(self):
        return 50

    def torch_dtype(self):
        import torch
        return getattr(torch, self.config.get('dtype', 'bfloat16'))

    def read_stats(self):
        return read_action_stats(self.checkpoint, self.config.get('stats_key', 'arx_acone'))

    def load(self):
        from .patches import check
        import torch
        from lerobot.configs.policies import PreTrainedConfig
        from lerobot.dataset_schemas import get_schema
        from lerobot.policies.qwen3_5vla_ki.transform_qwen3_5vla_ki import Qwen3_5KIChatProcessorTransformFn
        from lerobot.policies.qwen3_5vla_ki_wan import Qwen3_5VLAKIWanConfig, Qwen3_5VLAKIWanPolicy
        from lerobot.transforms.core import (NormalizeTransformFn, RemapImageKeyTransformFn,
                                             ResizeImagesWithPadFn, UnNormalizeTransformFn, compose)

        check()
        if self._closed:
            raise RuntimeError('backend is closed')
        if not torch.cuda.is_available():
            raise RuntimeError('Qwen3.5 policy requires a CUDA GPU')
        if not self.checkpoint.is_dir():
            raise FileNotFoundError(f'checkpoint directory does not exist: {self.checkpoint}')
        cfg = PreTrainedConfig.from_pretrained(self.checkpoint, local_files_only=True)
        if not isinstance(cfg, Qwen3_5VLAKIWanConfig):
            raise TypeError(f'unsupported checkpoint type: {type(cfg).__name__}')
        if cfg.chunk_size != self.chunk_size:
            raise ValueError(f'checkpoint chunk_size must be 50, got {cfg.chunk_size}')
        cfg.compile_model = self.config.get('compile_model', False)
        cfg.compile_mode = self.config.get('compile_mode', 'reduce-overhead')
        cfg.inference_backend = self.config.get('inference_backend', 'optimized')
        cfg.action_loss_only = self.config.get('action_loss_only', True)
        if cfg.inference_backend != 'optimized' or not cfg.action_loss_only:
            raise ValueError('only optimized action_loss_only inference is supported')

        torch.backends.cuda.matmul.allow_tf32 = True
        torch.backends.cudnn.benchmark = True
        self.policy_config = cfg
        self.policy = Qwen3_5VLAKIWanPolicy.from_pretrained(pretrained_name_or_path=self.checkpoint,
                                                          config=cfg, local_files_only=True)
        self.policy.cuda().to(self.torch_dtype()).eval()
        self.policy.requires_grad_(False)
        if self.config.get('workflow') == 'two_stage':
            from transformers import AutoTokenizer
            self.debug_tokenizer = AutoTokenizer.from_pretrained(cfg.vlm_model_name_or_path)

        obs_stats, act_stats = self.read_stats()
        mapping = get_schema(self.config.get('schema_key', 'arx_acone')).image_mapping
        self.input_transforms = compose([
            ResizeImagesWithPadFn(height=self.config.get('image_height', 224),
                                  width=self.config.get('image_width', 224), mapping=mapping),
            RemapImageKeyTransformFn(mapping=mapping),
            NormalizeTransformFn(selected_keys=['observation.state'], norm_stats=obs_stats),
            Qwen3_5KIChatProcessorTransformFn(mode='eval'),
        ])
        self.unnormalize = UnNormalizeTransformFn(selected_keys=['action'], norm_stats=act_stats)

    def make_benchmark_inputs(self):
        import torch
        dtype = self.torch_dtype()
        batch = {'task': ['dummy sample'], 'observation.pixel_values': torch.rand(1, 768, 1536, dtype=dtype).cuda(),
                 'observation.image_grid_thw': torch.tensor([[[1, 16, 16]] * 3]).cuda(),
                 'observation.input_ids': torch.tensor([[248056] * 192 + [777] * 54]).cuda(),
                 'observation.attention_mask': torch.ones(1, 246, dtype=torch.long).cuda(),
                 'observation.state': torch.rand(1, 16, dtype=dtype).cuda(),
                 'action': torch.rand(1, self.chunk_size, 16, dtype=dtype).cuda()}
        for index in range(3):
            key = f'observation.images.image{index}'
            batch[key] = torch.rand(1, 3, 224, 224, dtype=dtype).cuda()
            batch[key + '_mask'] = torch.tensor([True]).cuda()
        return batch

    def warmup(self):
        import torch
        if self.policy is None:
            raise RuntimeError('backend is not loaded')
        batch = self.make_benchmark_inputs()
        with torch.no_grad():
            for _ in range(self.config.get('warmup_runs', 2)):
                self.policy.predict_action_chunk(batch)
        torch.cuda.synchronize()

    def state_with_offsets(self, qpos):
        state = np.array(qpos, dtype=np.float32, copy=True)
        if state.shape != (14,) or not np.isfinite(state).all():
            raise ValueError('qpos must be finite with shape (14,)')
        for joint, adjustment in self.config.get('state_offsets', {}).items():
            state[int(joint)] += adjustment
        return state

    def _prepare_inputs(self, qpos, images, instruction):
        import torch
        data = {'task': instruction, 'observation.state': torch.from_numpy(self.state_with_offsets(qpos)).cuda()}
        for camera, target in _CAMERA_KEYS.items():
            pixels = np.asarray(images[camera])
            if pixels.dtype != np.uint8 or pixels.ndim != 3 or pixels.shape[-1] != 3:
                raise ValueError(f'{camera} must be RGB uint8 HWC')
            frame = torch.from_numpy(pixels.copy()).cuda().to(self.torch_dtype())
            data[f'images.rgb.{target}'] = frame.div_(255).permute(2, 0, 1)
        return self.batch_sample(self.input_transforms(data))

    def batch_sample(self, sample):
        import torch
        batch = {}
        for key, value in sample.items():
            if key == 'task':
                batch[key] = [value]
            else:
                tensor = value.unsqueeze(0).cuda()
                if tensor.dtype not in (torch.long, torch.bool):
                    tensor = tensor.to(self.torch_dtype())
                batch[key] = tensor
        return batch

    def finalize_actions(self, prediction, qpos):
        import torch
        if prediction.ndim != 3 or prediction.shape[:2] != (1, self.chunk_size) or prediction.size(2) < 16:
            raise ValueError('invalid prediction shape, expected [1,50,>=16]')
        joints = self.unnormalize({'action': prediction[0, :, list(_ACTION_COLUMNS)]})['action']
        if self.config.get('action_mode', 'delta') == 'delta':
            anchor = np.array(qpos, copy=True)
            anchor[[6, 13]] = 0
            joints = joints + torch.as_tensor(anchor, device=joints.device, dtype=joints.dtype)
        array = joints.detach().float().cpu().numpy()
        if array.shape != (self.chunk_size, 14) or not np.isfinite(array).all():
            raise ValueError('expected finite actions with shape [50,14]')
        return array

    def _attach_subtask(self, inputs):
        import torch
        from transformers import StoppingCriteria, StoppingCriteriaList
        tokens, mask = inputs['observation.input_ids'], inputs['observation.attention_mask']
        lower, upper = self.policy_config.action_token_min, self.policy_config.action_token_max
        if self._subtask_tokens is None or self._subtask_uses_left == 0:
            keep = (tokens < lower) | (tokens > upper)
            if not bool(keep.all()):
                if tokens.shape[0] != 1:
                    raise ValueError('FAST token stripping requires batch size 1')
                tokens = tokens[:, keep[0]]
                mask = mask[:, keep[0]]

            class FirstAction(StoppingCriteria):
                def __call__(self, input_ids, scores, **kwargs):
                    tail = input_ids[:, -1]
                    return bool(((lower <= tail) & (tail <= upper)).all())

            pixels = inputs['observation.pixel_values']
            encoded = self.policy.model.qwen3_5_with_expert.qwen3_5.generate(
                input_ids=tokens, attention_mask=mask, pixel_values=pixels.reshape(-1, pixels.size(-1)),
                image_grid_thw=inputs['observation.image_grid_thw'].reshape(-1, 3), do_sample=False,
                stopping_criteria=StoppingCriteriaList([FirstAction()]),
                max_new_tokens=self.config.get('subtask_max_new_tokens', 128))
            extra = encoded[:, tokens.shape[1]:]
            boundaries = ((extra[0] >= lower) & (extra[0] <= upper)).nonzero()
            if len(boundaries):
                extra = extra[:, :int(boundaries[0, 0])]
            self._subtask_tokens = extra.clone()
            self._subtask_uses_left = self.config.get('subtask_refresh_chunks', 3)
            if encoded.size(1) > tokens.size(1):
                text = self.debug_tokenizer.decode(extra[0].tolist(), skip_special_tokens=True).strip()
                print(f'  generated subtask: {text!r}')
        suffix = self._subtask_tokens.to(tokens.device)
        inputs['observation.input_ids'] = torch.cat((tokens, suffix), dim=1)
        inputs['observation.attention_mask'] = torch.cat((mask, torch.ones_like(suffix, dtype=mask.dtype)), dim=1)
        inputs['observation.fast_token_mask'] = torch.zeros_like(inputs['observation.input_ids'], dtype=torch.bool)

    def predict(self, qpos, images, instruction):
        import torch
        if self._closed or self.policy is None:
            raise RuntimeError('backend is not loaded')
        with torch.no_grad():
            batch = self._prepare_inputs(qpos, images, instruction)
            two_stage = self.config.get('workflow') == 'two_stage'
            if two_stage:
                self._attach_subtask(batch)
            prediction = self.policy.predict_action_chunk(batch)
            if two_stage:
                self._subtask_uses_left -= 1
            return self.finalize_actions(prediction, qpos)

    def reset_context(self):
        self._subtask_uses_left = 0
        self._subtask_tokens = None

    def close(self):
        if not self._closed:
            self._closed = True
            self.reset_context()
            self.policy = self.policy_config = self.input_transforms = self.unnormalize = self.debug_tokenizer = None
            import torch
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
