"""A2 checkpoint loading uses the real model with a small hidden size."""
import pytest

from model_fixtures import checkpoint as checkpoint


@pytest.mark.usefixtures('isolated_vendor')
@pytest.mark.parametrize('device', ['cpu', 'cuda'])
def test_loads_once_without_base_weights_and_matches_actions(checkpoint, device):
    import torch
    from rc_a2_optimized.graphs import euler_reference

    backend, config, policy_type, reference = checkpoint
    if device == 'cuda' and not torch.cuda.is_available():
        pytest.skip('requires CUDA')
    backend.device = torch.device(device)
    actual = backend._load_policy(policy_type, config).to(device=backend.device).eval()
    reference.to(device=backend.device)
    assert backend.monitor()['checkpoint_load_path'] == 'single_checkpoint'
    # The base directory contains a config and deliberately has no weights.
    assert not list(backend.checkpoint.joinpath('vlm').glob('*.safetensors'))
    assert actual.model.qwen.get_input_embeddings().weight is actual.model.qwen.get_output_embeddings().weight
    for name, value in reference.state_dict().items():
        torch.testing.assert_close(actual.state_dict()[name], value, rtol=0, atol=0)
    for name, value in reference.named_buffers():
        torch.testing.assert_close(actual.get_buffer(name), value, rtol=0, atol=0)

    noise = torch.randn((1, config.chunk_size, config.max_action_dim), generator=torch.Generator().manual_seed(7)).to(device)
    with torch.no_grad():
        outputs = []
        for policy in (reference, actual):
            inputs = torch.tensor([[1, 2]], device=device)
            kv = policy.model.qwen.model.language_model(input_ids=inputs, use_cache=True).past_key_values
            outputs.append(euler_reference(policy.model, 2, kv, torch.ones_like(inputs, dtype=torch.bool),
                                           torch.zeros((4, 1, 1), dtype=torch.long, device=device),
                                           torch.zeros((1, config.max_state_dim), device=device), noise))
    assert outputs[0].isfinite().all()
    torch.testing.assert_close(*outputs, rtol=0, atol=0)


@pytest.mark.usefixtures('isolated_vendor')
def test_single_checkpoint_rejects_incomplete_state(checkpoint, tmp_path):
    from safetensors.torch import load_file, save_file

    backend, config, policy_type, _ = checkpoint
    weights = load_file(backend.checkpoint / 'model.safetensors')
    del weights['model.action_out_proj.weight']
    broken = tmp_path / 'broken'
    broken.mkdir()
    save_file(weights, broken / 'model.safetensors')
    backend.checkpoint = broken
    with pytest.raises(RuntimeError, match='model.action_out_proj.weight'):
        backend._load_policy(policy_type, config)


@pytest.mark.usefixtures('isolated_vendor')
def test_checkpoint_with_both_saved_tables_uses_legacy_path(checkpoint, tmp_path, monkeypatch):
    from safetensors.torch import load_file, save_file

    backend, config, policy_type, reference = checkpoint
    weights = load_file(backend.checkpoint / 'model.safetensors')
    for name in ('model.qwen.model.language_model.embed_tokens.weight', 'model.qwen.lm_head.weight'):
        weights[name] = reference.state_dict()[name].clone()
    legacy = tmp_path / 'legacy'
    legacy.mkdir()
    save_file(weights, legacy / 'model.safetensors')
    backend.checkpoint = legacy
    calls = []

    def load_old(path, **kwargs):
        calls.append((path, kwargs))
        return reference

    monkeypatch.setattr(policy_type, 'from_pretrained', load_old)
    assert backend._load_policy(policy_type, config) is reference
    assert calls == [(legacy, {'config': config, 'local_files_only': True})]
    assert backend.monitor()['checkpoint_load_path'] == 'legacy'

@pytest.mark.parametrize("checkpoint", [1, 2], ids=["single-head", "grouped-query"], indirect=True)
def test_flow_graph_body_matches_eager_on_short_and_padded_prefixes(checkpoint):
    import torch
    from rc_a2_optimized.graphs import FlowSampler, _expert_attention, euler_reference

    _, config, _, policy = checkpoint
    model = policy.model.eval()
    sampler = FlowSampler(model, num_steps=2, max_prefix_len=4)
    rng = torch.Generator().manual_seed(381)
    noise = torch.randn(sampler.noise.shape, generator=rng)
    state = torch.randn((1, config.max_state_dim), generator=rng)
    for length in (4, 2):
        ids = torch.arange(1, length + 1)[None]
        mask = torch.ones_like(ids, dtype=torch.bool)
        anchor = torch.full((4, 1, 1), length - 1)
        with torch.no_grad():
            kv = model.qwen.model.language_model(input_ids=ids, use_cache=True).past_key_values
            expected = euler_reference(model, 2, kv, mask, anchor, state, noise)
            assert sampler.load(kv, mask, anchor, state)
            sampler.noise.copy_(noise)
            with _expert_attention(model.action_expert, "sdpa"):
                sampler._run()
        torch.testing.assert_close(sampler.output, expected, rtol=0, atol=0.05)
