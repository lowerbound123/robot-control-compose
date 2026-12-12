from pathlib import Path
from types import SimpleNamespace
import importlib.util
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]


def tiny_language_model(module):
    import torch
    tokens = module.UnifiedSpecialTokenIds(*range(module.CONTROL_TOKEN_START, module.CONTROL_TOKEN_END))
    embedding = torch.nn.Embedding(module.IBQ_TOKEN_START, 3)
    head = torch.nn.Linear(3, module.IBQ_TOKEN_START, bias=False)
    with torch.no_grad():
        embedding.weight.zero_()
        head.weight.zero_()
        embedding.weight[9] = torch.tensor([1., 0., 0.])
        embedding.weight[100] = torch.tensor([0., 1., 0.])
        embedding.weight[101] = torch.tensor([0., 0., 1.])
        head.weight[100, 0] = head.weight[101, 1] = head.weight[tokens.subtask_end, 2] = 1.

    calls = []
    def language_model(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(last_hidden_state=kwargs['inputs_embeds'],
                               past_key_values=kwargs.get('past_key_values', object()))

    model = module.Qwen3_5ContextVideoKIModel.__new__(module.Qwen3_5ContextVideoKIModel)
    torch.nn.Module.__init__(model)
    model.config = SimpleNamespace(max_subtask_tokens=4, constrained_decoding=True)
    model.special_tokens, model.vocab_size = tokens, module.IBQ_TOKEN_START
    model.qwen = SimpleNamespace(get_input_embeddings=lambda: embedding, get_output_embeddings=lambda: head,
                                 model=SimpleNamespace(language_model=language_model))
    model._prepare_generation_prefix = lambda batch, **kwargs: (batch.copy(), [[10]])
    def embed(batch):
        ids, mask = batch['observation.input_ids'], batch['observation.attention_mask']
        positions = torch.arange(ids.shape[1]).reshape(1, 1, -1).expand(4, 1, -1)
        return embedding(ids), mask, positions, torch.zeros(1, 1, dtype=torch.long), ids
    model.embed_prefix = embed
    batch = {'observation.input_ids': torch.tensor([[10]]),
             'observation.attention_mask': torch.tensor([[True]]),
             'observation.state': torch.zeros(1, 32),
             module.LANGUAGE_IDS_KEY: torch.tensor([[9, 0, 0, 0]]),
             module.LANGUAGE_LENGTH_KEY: torch.tensor([1]),
             module.LANGUAGE_GENERATE_KEY: torch.tensor([True])}
    return model, batch, calls


@pytest.fixture(scope='module')
def patch_module():
    pytest.importorskip("torch")
    pytest.importorskip("transformers")
    path = ROOT / 'vendor/lerobot/policies/qwen3_5vla/transformers_replace/models/qwen3_5/modeling_qwen3_5.py'
    name = 'transformers.models.qwen3_5._rc_history_patch'
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    yield module
    sys.modules.pop(name, None)


@pytest.fixture
def checkpoint(tmp_path, monkeypatch, request):
    torch = pytest.importorskip('torch')
    from safetensors.torch import save_model
    from transformers import AutoModelForImageTextToText, Qwen3_5Config
    from lerobot.policies.qwen3_5_context_video_ki import modeling_qwen3_5_context_video_ki as model

    heads = getattr(request, 'param', 1)
    vlm = tmp_path / 'vlm'
    qwen_config = Qwen3_5Config(
        tie_word_embeddings=True,
        text_config=dict(vocab_size=model.IBQ_TOKEN_START, hidden_size=8 * heads, intermediate_size=16,
                         num_hidden_layers=2, num_attention_heads=heads, num_key_value_heads=1,
                         head_dim=8, layer_types=['linear_attention', 'full_attention'],
                         linear_num_key_heads=1, linear_num_value_heads=1, linear_key_head_dim=32,
                         linear_value_head_dim=32),
        vision_config=dict(depth=1, hidden_size=8, intermediate_size=16, num_heads=2,
                           out_hidden_size=8, num_position_embeddings=16),
    )
    qwen_config.save_pretrained(vlm)
    config = model.Qwen3_5ContextVideoKIConfig(
        dtype='bfloat16', device='cpu', vlm_model_name_or_path=str(vlm),
        attn_implementation='sdpa', gradient_checkpointing=False,
        action_expert_hidden_size=8 * heads, action_expert_intermediate_size=16,
    )
    config.device = None
    tokenizer = object()
    tokens = model.UnifiedSpecialTokenIds(*range(model.CONTROL_TOKEN_START, model.CONTROL_TOKEN_END))
    monkeypatch.setattr(model.Qwen3_5Tokenizer, 'from_pretrained', lambda *a, **kw: tokenizer)
    from lerobot.policies.sagevla_a2 import modeling_sagevla_a2
    monkeypatch.setattr(modeling_sagevla_a2, 'ensure_unified_special_tokens', lambda t: tokens)
    backbone = AutoModelForImageTextToText.from_config(qwen_config, dtype=torch.bfloat16, attn_implementation='sdpa')
    backbone.save_pretrained(vlm)
    policy_type = model.Qwen3_5ContextVideoKIPolicy
    save_model(policy_type(config, qwen=backbone, tokenizer=tokenizer, special_tokens=tokens),
               tmp_path / 'model.safetensors')
    reference = policy_type.from_pretrained(tmp_path, config=config, local_files_only=True)
    for path in vlm.glob('*.safetensors'):
        path.unlink()
    from rc_a2_optimized.a2.backend import OptimizedBackend
    backend = OptimizedBackend({'model': {'checkpoint': str(tmp_path)}})
    backend.device = torch.device('cpu')
    return backend, config, policy_type, reference
