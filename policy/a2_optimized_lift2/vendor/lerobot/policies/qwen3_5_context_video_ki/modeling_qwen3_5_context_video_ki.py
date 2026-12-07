"""Historical import path for the public SageVLA-A2 checkpoint implementation."""
from lerobot.policies.sagevla_a2.modeling_sagevla_a2 import (
    CTX_TOKEN_START, CONTROL_TOKEN_START, CONTROL_TOKEN_END, IBQ_TOKEN_START, UnifiedSpecialTokenIds,
    LANGUAGE_GENERATE_KEY, LANGUAGE_IDS_KEY, LANGUAGE_LENGTH_KEY, ORDER_ACTION_FIRST,
    Qwen3_5Tokenizer, VIDEO_GRID_THW_KEY, PIXEL_VALUES_VIDEOS_KEY, ensure_unified_special_tokens,
    resolve_local_snapshot, _flat_video_grid, _inference_autocast, _fp32_head,
    create_sinusoidal_pos_embedding, make_att_2d_masks,
    SageVLAA2 as Qwen3_5ContextVideoKIModel, SageVLAA2Policy,
)
from .configuration_qwen3_5_context_video_ki import Qwen3_5ContextVideoKIConfig


class Qwen3_5ContextVideoKIPolicy(SageVLAA2Policy):
    config_class = Qwen3_5ContextVideoKIConfig
    name = "qwen3_5_context_video_ki"

    @classmethod
    def from_pretrained(cls, path, *, strict=True, **kwargs):
        return super().from_pretrained(path, strict=strict, **kwargs)
