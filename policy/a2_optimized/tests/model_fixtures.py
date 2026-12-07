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
