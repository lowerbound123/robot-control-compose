"""Deserialize legacy KI configuration keys over the public SageVLA-A2 model."""
from dataclasses import dataclass
from lerobot.configs.policies import PreTrainedConfig
from lerobot.policies.sagevla_a2.configuration_sagevla_a2 import SageVLAA2Config
from lerobot.policies.sagevla_a2.ibq_codec import IBQ_REPO_ID
from lerobot.policies.sagevla_a2.tokenization_sagevla_a2 import (
    DEFAULT_FAST_TOKENIZER_NAME, FUTURE_VIEW_SAMPLING_HEAD_PLUS, LOSS_SOFTMAX_UNIFIED,
)


@PreTrainedConfig.register_subclass("qwen3_5_context_video_ki")
@dataclass
class Qwen3_5ContextVideoKIConfig(SageVLAA2Config):
    vlm_model_name_or_path: str = 'Qwen/Qwen3.5-2B'
    action_tokenizer_name: str = DEFAULT_FAST_TOKENIZER_NAME
    ibq_model_name_or_path: str = IBQ_REPO_ID
    dtype: str = 'bfloat16'
    attn_implementation: str = 'flash_attention_2'
    chunk_size: int = 50
    n_action_steps: int = 50
    max_state_dim: int = 32
    max_action_dim: int = 32
    max_prompt_tokens: int = 1408
    max_subtask_tokens: int = 64
    max_action_tokens: int = 256
    future_first_probability: float = 0.0
    inference_order: str = 'action_first'
    generate_subtask: bool = False
    future_image_indices: tuple[int, ...] = (0,)
    image_resize_mode: str = 'pad'
    image_resize_long_side: int = 256
    ibq_image_resize_mode: str = 'long_side'
    cond_frame_enabled: bool = True
    max_num_views: int = 3
    ibq_grid_positions: bool = True
    future_view_sampling: str = FUTURE_VIEW_SAMPLING_HEAD_PLUS
    predict_future_images: bool = False
    tokenize_state: bool = False
    action_loss_weight: float = 1.0
    future_loss_weight: float = 1.0
    subtask_loss_weight: float = 1.0
    loss_softmax_domain: str = LOSS_SOFTMAX_UNIFIED
    constrained_decoding: bool = True
    inference_backend: str = 'standard'
    image_resolution: tuple[int, int] = (256, 256)
    empty_cameras: int = 0
    gradient_checkpointing: bool = False
    compile_model: bool = False
    compile_mode: str = 'max-autotune'
    freeze_vision_encoder: bool = False
    device: str | None = None
    optimizer_lr: float = 2.5e-05
    optimizer_betas: tuple[float, float] = (0.9, 0.95)
    optimizer_eps: float = 1e-08
    optimizer_weight_decay: float = 0.01
    optimizer_grad_clip_norm: float = 1.0
    scheduler_warmup_steps: int = 1000
    scheduler_decay_steps: int = 30000
    scheduler_decay_lr: float = 2.5e-06
    action_expert_hidden_size: int | None = 1024
    action_expert_intermediate_size: int | None = 3072
    num_flow_matching_samples: int = 4
    num_inference_steps: int = 10
    time_sampling_beta_alpha: float = 1.5
    time_sampling_beta_beta: float = 1.0
    time_sampling_scale: float = 0.999
    time_sampling_offset: float = 0.001
    min_period: float = 0.004
    max_period: float = 4.0
    knowledge_insulation: bool = False
    block_action_attend_fast_tokens: bool = True
    use_sdpa: bool = True
    use_causal_prefix_sdpa: bool = False
    use_efficient_suffix_sdpa: bool = False
    use_bf16_joint_hidden: bool = False
    use_compiled_pointwise: bool = False
    inference_action_type: str = 'fm'
    fm_loss_weight: float = 10.0
    vqa_loss_weight: float = 1.0
    train_expert_only: bool = False
    optimizer_type: str = 'adamw'
    optimizer_fused: bool | None = None
    muon_lr: float | None = None
    muon_weight_decay: float | None = None
    muon_momentum: float = 0.95
    muon_nesterov: bool = True
    muon_ns_steps: int = 5
    muon_adjust_lr_fn: str = 'match_rms_adamw'
    gradient_checkpointing_vision: bool = True
    gradient_checkpointing_decoder: bool = True
    gradient_checkpointing_decoder_stride: int = 1
    gradient_checkpointing_decoder_skip_stride: int = 0
    gradient_checkpointing_decoder_uncheckpointed_full_layers: int = 0
    context_enabled: bool = True
    context_slot_count: int = 16
    context_slot_stride: int = 30
    context_fps: float = 30.0
    context_view_index: int = 0
    context_resize_long_side: int | None = None
    demo_probability: float = 0.0
    hist_probability: float = 0.5
    goal_probability: float = 0.0
    current_view_dropout_probability: float = 0.0
    task_dropout_probability: float = 0.4
    context_meta_position: str = 'first'
    memory_probability: float = 0.0
    scene_probability: float = 0.0
    subtask_probability: float = 1.0
