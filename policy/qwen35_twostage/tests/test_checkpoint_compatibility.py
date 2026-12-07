"""Numeric fixture for the legacy KI/Wan action path, using two tiny Qwen layers."""
import hashlib
import json
from pathlib import Path

import pytest


def test_legacy_weight_layout_and_two_step_action_denoising(tmp_path, monkeypatch):
    torch = pytest.importorskip('torch')
    pytest.importorskip('transformers')
    from safetensors.torch import load_model, save_model
    from transformers.models.qwen3_5 import Qwen3_5Config, Qwen3_5ForConditionalGeneration
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / 'vendor'))
    from lerobot.policies.qwen3_5vla_ki import modeling_qwen3_5vla_ki as backbone
    from lerobot.policies.qwen3_5vla_ki_wan import Qwen3_5VLAKIWanConfig, Qwen3_5VLAKIWanPolicy

    text = dict(hidden_size=32, intermediate_size=48, num_hidden_layers=2, num_attention_heads=2,
                num_key_value_heads=1, head_dim=16, vocab_size=128,
                layer_types=['linear_attention', 'full_attention'], linear_key_head_dim=8, linear_value_head_dim=8,
                linear_num_key_heads=2, linear_num_value_heads=2, rope_parameters={
                    'rope_type': 'default', 'rope_theta': 10000., 'mrope_section': [1, 1, 0], 'partial_rotary_factor': .25})
    vision = dict(depth=1, hidden_size=32, intermediate_size=48, num_heads=2, out_hidden_size=32,
                  num_position_embeddings=16, patch_size=4, temporal_patch_size=2, spatial_merge_size=2)
    tiny = Qwen3_5Config(text_config=text, vision_config=vision, image_token_id=119,
                         vision_start_token_id=117, vision_end_token_id=118)
    monkeypatch.setattr(backbone.Qwen3_5ForConditionalGeneration, 'from_pretrained',
                        lambda *args: Qwen3_5ForConditionalGeneration(tiny))
    monkeypatch.setattr(backbone.Qwen3_5Tokenizer, 'from_pretrained', lambda *args: object())
    # Token IDs are provided explicitly, so there is no vocabulary or remote model download.
    monkeypatch.setattr(backbone, 'ensure_qwen35_action_tokens', lambda *args: None)
    config = Qwen3_5VLAKIWanConfig(device='cpu', dtype='float32', action_expert_hidden_size=32,
        action_expert_intermediate_size=48, action_loss_only=True, inference_backend='optimized', num_learnable_tokens=3)
    policy = Qwen3_5VLAKIWanPolicy(config).eval()
    keys = {key: list(value.shape) for key, value in policy.state_dict().items()}
    encoded = json.dumps(keys, sort_keys=True, separators=(',', ':')).encode()
    # Layout and numerical reference were captured from the pre-migration policy.
    assert hashlib.sha256(encoded).hexdigest() == '7016d518b40bd2c7ccf1cef239e2167bcbb55588d431d8ca018b395979d7a94e'
    with torch.no_grad():
        for key, parameter in policy.named_parameters():
            offset = hashlib.sha256(key.encode()).digest()[0]
            values = torch.arange(parameter.numel(), dtype=torch.float32)
            parameter.copy_(0.07 * ((values + offset).remainder(29) / 14 - 1).reshape(parameter.shape))
        weights = tmp_path / 'model.safetensors'
        save_model(policy, weights)
        restored = Qwen3_5VLAKIWanPolicy(config).eval()
        load_model(restored, weights, strict=True, device='cpu')

        model = restored.model
        state = restored.prepare_state({'observation.state': torch.linspace(-1, 1, 14)[None]})
        action = torch.linspace(-1, 1, 1600).reshape(1, 50, 32)
        ids = torch.tensor([[17, 117, 119, 118, 22]])
        pixels = torch.linspace(0, 1, 384).reshape(1, 4, 96)
        grid = torch.tensor([[[1, 2, 2]]])
        prefix, padding, segments = model.embed_prefix(pixels, grid, ids, torch.ones_like(ids))
        positions, _ = model.get_position_ids(ids, grid, padding)
        mask = model._prepare_attention_masks_4d(backbone.make_att_2d_masks(padding, segments))
        _, cache = model.qwen3_5_with_expert.forward(attention_mask=mask, position_ids=positions,
            inputs_embeds=[prefix, None], use_cache=True, knowledge_insulation=True)
        keys_values = model._extract_prefix_kv(cache)
        last = positions.amax(dim=-1, keepdim=True)
        mask, positions = model._build_static_mask_and_pos(padding, last, None, torch.float32)
        for t in (1., .5):
            delta = model._denoise_step_fast(state, padding, keys_values, last, action, torch.tensor([t]),
                                             attention_mask_4d=mask, position_ids=positions)
            action = action - .5 * delta
        torch.testing.assert_close(action.flatten()[[0, 23, 122, 379, 1599]],
            torch.tensor([-0.753277123, -1.044047594, -1.388917446, -0.860248685, 1.153877735]),
            atol=1e-5, rtol=1e-5)
