"""Adapt serialized processor fields and RC history observations to public SageVLA-A2."""
from dataclasses import dataclass
from lerobot.policies.sagevla_a2.transform_sagevla_a2 import (
    SageVLAA2ProcessorTransformFn, CONTEXT_SLOTS_KEY, DEFAULT_FAST_TOKENIZER_NAME,
    FUTURE_VIEW_SAMPLING_ALL, _single_chw_image,
)
from lerobot.transforms.core import DataTransformFn


@DataTransformFn.register_subclass("qwen3_5_context_video_ki_processor")
@dataclass
class Qwen3_5ContextVideoKIProcessorTransformFn(SageVLAA2ProcessorTransformFn):
    batch_uint8_history = False
    vlm_model_name_or_path: str = 'Qwen/Qwen3.5-2B'
    max_prompt_tokens: int = 350
    max_subtask_tokens: int = 64
    max_action_tokens: int = 256
    max_state_dim: int = 32
    future_first_probability: float = 0.5
    inference_order: str = 'future_first'
    generate_subtask: bool = True
    future_image_indices: tuple[int, ...] = (0,)
    available_view_indices: tuple[int, ...] = ()
    max_future_grid_hw: tuple[int, int] = (16, 16)
    ibq_image_resize_mode: str = 'long_side'
    ibq_image_resolution: tuple[int, int] = (256, 256)
    max_num_views: int = 3
    max_predicted_views: int = 1
    cond_frame_enabled: bool = True
    future_view_sampling: str = FUTURE_VIEW_SAMPLING_ALL
    predict_future_images: bool = True
    tokenize_state: bool = False
    task_key: str = 'task'
    subtask_key: str = 'sub_task'
    action_mode: str = 'joint'
    context_slot_count: int = 16
    context_fps: float = 30.0
    context_view_index: int = 0
    context_meta_position: str = 'first'
    memory_key: str = 'previous_sub_task'
    scene_key: str = 'scene_caption'
    memory_probability: float = 0.0
    scene_probability: float = 0.0
    subtask_probability: float = 1.0

    def _slots(self, data):
        return self._history(data)

    def build_inference(self, sample, *, contexts=(), **kwargs):
        return super().build_inference(sample, history=contexts, **kwargs)
