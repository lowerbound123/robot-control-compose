"""Exercise the deployed prompt/feature path using small deterministic CPU weights."""
import importlib
import threading
from types import SimpleNamespace

import numpy as np
import pytest

from test_a2_optimized import entrypoint
from test_a2_optimized_load import checkpoint
from test_qwen35_history_backend import isolated_vendor
from test_qwen35_history_language_backend import tiny_language_model
from test_qwen35_history_runtime import config, step


@pytest.mark.usefixtures('isolated_vendor')
@pytest.mark.parametrize('has_history', [False, True])
@pytest.mark.parametrize('fields', [('Memory', 'Scene', 'Subtask'), ('Subtask',)])
def test_refresh_reuses_visual_features_and_actions_receive_exact_cached_tokens(has_history, fields, monkeypatch, request):
    torch = pytest.importorskip('torch')
    entry = entrypoint()
    module = importlib.import_module('lerobot.policies.qwen3_5_context_video_ki.modeling_qwen3_5_context_video_ki')
    backend_cls = importlib.import_module('_a2_test.backend').OptimizedBackend
    model, _, calls = tiny_language_model(module)
    # Restore the production semantic-prefix extraction and multimodal embedding.
    del model._prepare_generation_prefix, model.embed_prefix
    model.config.max_state_dim = 2
    model.state_projection = torch.nn.Linear(2, 3)
    model.qwen.config = SimpleNamespace(image_token_id=17, video_token_id=18)
    encoded = []
    model.qwen.model.visual = SimpleNamespace(spatial_merge_size=1)
    rows = []

    def encode_view(name, pixels, grid):
        encoded.append(name)
        return pixels
    def positions(ids, grid, mask, **kwargs):
        rows.append(ids[0].tolist())
        return torch.arange(ids.shape[1]).reshape(1, 1, -1).expand(4, 1, -1), torch.zeros(1, 1, dtype=torch.long)
    model._build_position_ids = positions
    decoded = ['Memory: found cable\nScene: cable on table\nSubtask: pull cable']
    model.__dict__['_tokenizer'] = SimpleNamespace(batch_decode=lambda *args, **kwargs: decoded)
    tokens = model.special_tokens
    headers = []
    def process(sample, *, generate, **kwargs):
        headers.append(generate)
        row = [11 if generate else 10, 17, 17, 17, *([18] if has_history else []), tokens.learned_state, tokens.action_image]
        batch = {'observation.input_ids': torch.tensor(row), 'observation.attention_mask': torch.ones(len(row)),
                 'observation.state': torch.zeros(2), 'observation.pixel_values': torch.ones(3, 3),
                 'observation.image_grid_thw': torch.ones(3, 3, dtype=torch.long),
                 module.LANGUAGE_IDS_KEY: torch.tensor([9]), module.LANGUAGE_LENGTH_KEY: torch.tensor(int(bool(generate))),
                 module.LANGUAGE_GENERATE_KEY: torch.tensor(bool(generate))}
        if has_history:
            batch[module.PIXEL_VALUES_VIDEOS_KEY] = torch.full((1, 3), 2.)
            batch[module.VIDEO_GRID_THW_KEY] = torch.ones(1, 3, dtype=torch.long)
        return batch
    def load(backend):
        backend.model, backend.device = model, torch.device('cpu')
        backend.chunk_size, backend.history_slot_count, backend.history_slot_stride = 50, 2, 1
        backend.processor = SimpleNamespace(build_inference=process)
        backend._encode_view = encode_view
        backend.resize_history = lambda image: image.copy()
        backend.prepare_sample = lambda *args: {}
        backend.sampler = SimpleNamespace(sample=lambda *args: np.zeros((50, 14), np.float32))
        backend.finalize_actions = lambda actions, qpos: actions

    from rc_qwen35_history.backend import HistoryBackend
    monkeypatch.setattr(backend_cls, 'load', load)
    monkeypatch.setattr(HistoryBackend, 'warmup', lambda b: b.eager_prefix(b.build_input(None, {}, 'warmup', ())))
    monkeypatch.setattr(backend_cls, '_warm_language', lambda *args: None)
    monkeypatch.setattr(torch.cuda, 'synchronize', lambda *args: None)
    settings = {**config(timeout=10), 'model': {'checkpoint': '/unused'}, 'inference': {'generate_language': fields}}
    policy = entry.OptimizedPolicy(settings)
    request.addfinalizer(policy.close)
    backend = policy.backend
    assert headers == [()] and not backend.language_ids
    headers.clear()
    encoded.clear()
    rows.clear()
    calls.clear()
    encoders = ['image', 'video'] if has_history else ['image']
    initial = policy.monitor()
    assert initial['memory'] == initial['scene'] == initial['subtask'] == ''
    assert step(policy, [], 0).shape == (50, 14)
    assert backend.language_ids == (9, 100, 101)
    assert rows[0][-2:] == [tokens.subtask_start, 9]
    assert rows[-1] == [*rows[0], 100, 101, tokens.subtask_end]
    lang_prefix = calls[0]['inputs_embeds']
    torch.testing.assert_close(calls[-1]['inputs_embeds'][:, :lang_prefix.shape[1]], lang_prefix)
    cold = policy.monitor()
    assert cold['language_refresh_completed'] == 1 and cold['language_refresh_pending'] == 0
    assert cold['subtask'] == 'pull cable'
    assert cold['memory'] == ('found cable' if 'Memory' in fields else '')
    assert cold['scene'] == ('cable on table' if 'Scene' in fields else '')
    assert cold['subtask_prefill_ms'] > 0 and cold['subtask_decode_ms'] > 0
    assert cold['subtask_ms'] >= sum(cold[key] for key in (
        'subtask_queue_ms', 'subtask_prepare_ms', 'subtask_prefill_ms', 'subtask_decode_ms', 'subtask_post_ms'))
    assert encoded == encoders and headers == [fields]
    policy.resume()
    for count in (1, 2):
        step(policy, [], count)
    assert policy.monitor()['language_refresh_completed'] == 1
    assert rows[-1][-5:] == [tokens.subtask_start, 9, 100, 101, tokens.subtask_end]
    # Hold the fourth chunk's background refresh before publication.
    entered, release = threading.Event(), threading.Event()
    def decode_refresh(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return ['Scene: cable in gripper\nSubtask: lift cable']
    with monkeypatch.context() as patch:
        patch.setattr(model._tokenizer, 'batch_decode', decode_refresh)
        try:
            assert step(policy, [], 3).shape == (50, 14)
            assert entered.wait(5)
            pending = policy.monitor()
            assert pending['language_refresh_pending'] == 1
            for key in ('memory', 'scene', 'subtask'):
                assert pending[key] == cold[key]
        finally:
            release.set()
        policy._executor.submit(lambda: None).result()
    warm = policy.monitor()
    assert warm['language_refresh_completed'] == 2 and warm['language_refresh_pending'] == 0
    assert warm['memory'] == ''  # The new segment omitted Memory.
    assert warm['scene'] == ('cable in gripper' if 'Scene' in fields else '')
    assert warm['subtask'] == 'lift cable'
    assert encoded == encoders * 4 and headers == [fields] * 4
    assert warm['subtask_prepare_ms'] == 0
    policy.resume()
    assert policy.monitor()['subtask'] == 'lift cable'
    policy.reset()
    reset = policy.monitor()
    assert backend.language_ids == () and reset['subtask_ms'] == 0
    assert reset['memory'] == reset['scene'] == reset['subtask'] == ''

    # An unusable first segment must not reach the closed action prefix.
    rows.clear()
    decoded[0] = 'Subtask: '
    with pytest.raises(ValueError, match='language'):
        step(policy, [], 0)
    assert len(rows) == 1 and rows[0][-2:] == [tokens.subtask_start, 9]
    assert not backend.language_ids
    failed = policy.monitor()
    assert failed['language_refresh_pending'] == failed['language_refresh_completed'] == 0
    assert 'no text' in failed['language_refresh_error'] and failed['context_state'] == 'failed'


@pytest.mark.usefixtures('isolated_vendor')
@pytest.mark.parametrize('device', ['cpu', 'cuda'])
def test_eager_prefix_reuses_grid_constants_and_matches_reference(checkpoint, device, monkeypatch):
    import torch
    from lerobot.policies.qwen3_5_context_video_ki import modeling_qwen3_5_context_video_ki as ki
    from rc_qwen35_history.graphs import euler_reference

    if device == 'cuda' and not torch.cuda.is_available():
        pytest.skip('requires CUDA')
    backend, _, _, reference = checkpoint
    backend.device = torch.device(device)
    model = backend.model = reference.to(backend.device).eval().model
    visual = model.qwen.model.visual
    visual.batch_equal_slices = True
    cfg = model.qwen.config
    cfg.vision_start_token_id, cfg.image_token_id, cfg.video_token_id = 12, 13, 14
    patch_dim = visual.patch_embed.proj.weight[0].numel()
    cached_grids = []
    interpolate = visual.fast_pos_embed_interpolate

    def counted(grid):
        cached_grids.append(grid.tolist())
        return interpolate(grid)

    monkeypatch.setattr(visual, 'fast_pos_embed_interpolate', counted)
    generator = torch.Generator().manual_seed(73)
    noise = torch.randn(1, model.config.chunk_size, model.config.max_action_dim, generator=generator).to(device)
    sampled = []

    def sample(kv, mask, anchor, state):
        sampled.append((kv, mask, anchor, state))
        return euler_reference(model, 2, kv, mask, anchor, state, noise)

    backend.sampler = SimpleNamespace(sample=sample)
    backend.finalize_actions = lambda prediction, qpos: prediction
    if device == 'cpu':
        monkeypatch.setattr(torch.cuda, 'synchronize', lambda *args: None)
    for index, depth in enumerate((0, 1, 1, 2)):
        row = [10, 12, *([13] * 4), *([22] * index), ki.CTX_TOKEN_START, *([12, 14] * depth),
               model.special_tokens.learned_state, model.special_tokens.action_image]
        ids = torch.tensor([*row, 0, 0])
        inputs = {'observation.input_ids': ids, 'observation.attention_mask': ids.ne(0),
                  'observation.state': torch.randn(model.config.max_state_dim, generator=generator),
                  'observation.image_grid_thw': torch.tensor([[1, 4, 4]]),
                  'observation.pixel_values': torch.randn(16, patch_dim, generator=generator),
                  ki.VIDEO_GRID_THW_KEY: torch.tensor([[depth, 2, 2]]) if depth else torch.empty(0, 3),
                  ki.PIXEL_VALUES_VIDEOS_KEY: torch.randn(depth * 4, patch_dim, generator=generator)}
        backend.generate_language = ('Subtask',) if index else ()
        backend.language_ids = (20, 21) if index else ()
        batch = backend.model_batch(inputs)
        with torch.no_grad(), ki._inference_autocast(model):
            prepared, (prompt,) = model._prepare_generation_prefix(batch, requested_order=ki.ORDER_ACTION_FIRST)
            if backend.language_ids:
                prompt += [model.special_tokens.subtask_start, *backend.language_ids, model.special_tokens.subtask_end]
                prepared['observation.input_ids'], prepared['observation.attention_mask'] = (
                    model._left_pad_prefixes([prompt], backend.device))
            _, expected_kv, mask, _, deltas = model._prefill_generation(prepared)
            anchor = model._cache_tail_positions(mask, deltas)
        with torch.no_grad():
            expected_actions = euler_reference(model, 2, expected_kv, mask, anchor, batch['observation.state'].float(), noise)
        backend.build_input = lambda *args: inputs
        cached_grids.clear()
        actual_actions, timings = backend.predict(None, None, 'task', ())
        actual_kv, actual_mask, actual_anchor, actual_state = sampled.pop()
        torch.testing.assert_close(actual_actions, expected_actions, rtol=0, atol=0)
        assert timings['action_camera_ms'] > 0 and timings['action_lm_prefill_ms'] > 0
        assert (timings['action_history_video_ms'] > 0) == bool(depth)
        assert len(cached_grids) == (1, 1, 0, 1)[index]
        torch.testing.assert_close(actual_mask, mask)
        torch.testing.assert_close(actual_anchor, anchor)
        torch.testing.assert_close(actual_state, batch['observation.state'].float(), rtol=0, atol=0)
        for field in ('key_cache', 'value_cache', 'conv_states', 'recurrent_states'):
            for actual, expected in zip(getattr(actual_kv, field), getattr(expected_kv, field), strict=True):
                if expected is not None:
                    torch.testing.assert_close(actual, expected, rtol=0, atol=0)


@pytest.mark.usefixtures('isolated_vendor')
@pytest.mark.parametrize(('stream', 'budget', 'expected', 'reads'), [
    ([7, -1, 99, 99], 4, [], [4]),
    ([1, 7, -1, 99], 4, [1], [4]),
    ([1, 2, 3, 7], 4, [1, 2, 3], [4]),
    ([1, 2, 3, 4, 7], 5, [1, 2, 3, 4], [4, 1]),
    ([1, 2, 3, 4, 5], 5, 'subtask_end', [4, 1]),
    ([1, -1, 7, 4], 4, 'vocabulary', [4]),
])
def test_four_step_batches_stop_at_first_eos(stream, budget, expected, reads):
    pytest.importorskip('torch')
    from rc_qwen35_history.a2.decode import decode_batches
    calls, tokens = [], []
    def batch(count):
        start = sum(calls)
        calls.append(count)
        return stream[start:start + count]
    chunks = decode_batches(batch, budget, 7, 10, tokens)
    if isinstance(expected, str):
        with pytest.raises((RuntimeError, ValueError), match=expected):
            list(chunks)
    else:
        assert len(list(chunks)) == len(reads) - 1
        assert tokens == expected
    assert calls == reads


@pytest.fixture
def fixed_weights():
    torch = pytest.importorskip('torch')
    with torch.random.fork_rng(devices=[]):
        torch.manual_seed(83)
        yield


@pytest.mark.usefixtures('isolated_vendor', 'fixed_weights')
@pytest.mark.parametrize('depth', [0, 2])
def test_warm_action_forks_language_cache_in_one_prefill(checkpoint, depth, monkeypatch):
    import torch
    from lerobot.policies.qwen3_5_context_video_ki import modeling_qwen3_5_context_video_ki as ki
    from rc_qwen35_history.a2.decode import EagerDecode, ReferenceDecode, fork_prefix

    backend, _, _, policy = checkpoint
    model = backend.model = policy.eval().model
    backend.generate_language = ('Subtask',)
    backend.language_ids = (20, 21, 22)
    cfg = model.qwen.config
    cfg.vision_start_token_id, cfg.image_token_id, cfg.video_token_id = 12, 13, 14
    row = [10, 12, *([13] * 4), ki.CTX_TOKEN_START, *([12, 14] * depth),
           model.special_tokens.learned_state, model.special_tokens.action_image]
    gen = torch.Generator().manual_seed(83)
    patch_dim = model.qwen.model.visual.patch_embed.proj.weight[0].numel()
    inputs = {'observation.input_ids': torch.tensor(row), 'observation.attention_mask': torch.ones(len(row)),
              'observation.state': torch.randn(model.config.max_state_dim, generator=gen),
              'observation.image_grid_thw': torch.tensor([[1, 4, 4]]),
              'observation.pixel_values': torch.randn(16, patch_dim, generator=gen),
              ki.VIDEO_GRID_THW_KEY: torch.tensor([[depth, 2, 2]]) if depth else torch.empty(0, 3),
              ki.PIXEL_VALUES_VIDEOS_KEY: torch.randn(depth * 4, patch_dim, generator=gen),
              ki.LANGUAGE_IDS_KEY: torch.tensor([20]), ki.LANGUAGE_LENGTH_KEY: torch.tensor(1),
              ki.LANGUAGE_GENERATE_KEY: torch.tensor(True)}
    action_ref, mask_ref, anchor_ref, state_ref = backend.eager_prefix(inputs)
    with torch.no_grad(), ki._inference_autocast(model):
        obs = backend._encode_observation(inputs)
        opened = [*row, model.special_tokens.subtask_start, 20]
        lang_ref, _ = backend._prefill(obs, opened)

    from rc_qwen35_history.backend import HistoryBackend
    monkeypatch.setattr(HistoryBackend, 'build_input', lambda *a, **kw: inputs)
    backend.config['inference'] = {'use_cuda_graph': False}
    monkeypatch.setattr(model.config, 'max_subtask_tokens', 4)
    with torch.no_grad():
        backend._warm_language((None, None, 'task', ()))
    assert backend.prefix_share_ready and backend.decode_runtime.eager_valid
    assert backend.decode_runtime.capacity == 0 and backend.language_ids == (20, 21, 22)

    forwards = []
    lm = model.qwen.model.language_model
    hook = lm.register_forward_pre_hook(lambda mod, a, kw: forwards.append(kw['inputs_embeds'].shape[1]),
                                        with_kwargs=True)
    try:
        backend.capture_refresh = True
        action, mask, anchor, state = backend.eager_prefix(inputs)
        snapshot = backend._refresh[-1]
        assert snapshot is not None
        for actual, expected in zip((mask, anchor, state), (mask_ref, anchor_ref, state_ref), strict=True):
            assert torch.equal(actual, expected)
        for name in ('key_cache', 'value_cache', 'conv_states', 'recurrent_states'):
            for x, y in zip(getattr(action, name), getattr(action_ref, name), strict=True):
                if x is not None:
                    assert torch.equal(x, y)
            for x, y in zip(getattr(snapshot[1], name), getattr(lang_ref[1], name), strict=True):
                if x is not None:
                    torch.testing.assert_close(x, y)
        assert forwards == [len(row) + 5]
        with torch.no_grad(), ki._inference_autocast(model):
            torch.testing.assert_close(snapshot[0], lang_ref[0])
            ref = ReferenceDecode(model, fork_prefix(lang_ref))
            runner = EagerDecode(model, fork_prefix(snapshot))
            assert torch.equal(ref.run(4), runner.run(4))
        forwards.clear()
        monkeypatch.setattr(model, '_greedy_subtask_tokens',
                            lambda h: torch.full((1,), model.special_tokens.subtask_end, device=h.device))
        monkeypatch.setattr(model, 'decode_subtasks', lambda ids: ['Subtask: done'])
        list(backend.refresh_language())
        assert forwards == [1] * 4
        assert backend.language_ids == (20,)
        metrics = backend.monitor()
        assert metrics['subtask_prefix_shared'] == 1 and metrics['subtask_prefill_ms'] == 0
        assert metrics['subtask_decode_batches'] == 1
    finally:
        hook.remove()


@pytest.mark.usefixtures('isolated_vendor', 'fixed_weights')
@pytest.mark.parametrize('device', ['cpu', 'cuda'])
def test_fixed_cache_continuation_and_reuse(checkpoint, device):
    import torch
    from rc_qwen35_history.a2.decode import DecodeGraph, ReferenceDecode, StaticDecodeCache, fork_prefix, token_step
    from lerobot.policies.qwen3_5_context_video_ki.modeling_qwen3_5_context_video_ki import _inference_autocast
    if device == 'cuda' and not torch.cuda.is_available():
        pytest.skip('requires CUDA')
    _, _, _, policy = checkpoint
    model = policy.to(device).eval().model
    lm = model.qwen.model.language_model
    capacity = 20
    graph = static = None
    with torch.no_grad(), _inference_autocast(model):
        for length in (9, 4, 10):
            row = torch.arange(length, device=device)[None]
            out = lm(input_ids=row, use_cache=True)
            delta = torch.zeros(1, 1, dtype=torch.long, device=device)
            prefix = out.last_hidden_state[:, -1], out.past_key_values, torch.ones_like(row).bool(), delta
            expected = ReferenceDecode(model, fork_prefix(prefix)).run(7)
            if device == 'cuda':
                graph = graph or DecodeGraph(model, prefix, capacity)
                graph.load(prefix)
                actual = torch.cat((graph.run(4).clone(), graph.run(3)))
            else:
                static = static or StaticDecodeCache(prefix[1], capacity)
                static.load(prefix[1], length)
                hidden = prefix[0]
                tokens = []
                for index in range(length, length + 7):
                    position = torch.tensor([index])
                    mask = (torch.arange(capacity) <= position).view(1, 1, 1, -1)
                    token, hidden = token_step(model, hidden, static, position, delta, mask)
                    tokens.append(token)
                actual = torch.cat(tokens)
            assert torch.equal(actual, expected)


@pytest.mark.usefixtures('isolated_vendor')
def test_graph_leases_are_exclusive_and_release_on_cancel_or_error(monkeypatch):
    import time
    torch = pytest.importorskip('torch')
    pytest.importorskip('transformers')
    from rc_qwen35_history.a2 import backend as backend_module, decode

    class Graph:
        def __init__(self, model, prefix, capacity):
            self.invalid = False

        def load(self, prefix):
            self.invalid = False

        def run(self, count):
            return torch.full((count,), -1 if self.invalid else 2)

    monkeypatch.setattr(decode, 'DecodeGraph', Graph)
    monkeypatch.setattr(backend_module, 'DecodeGraph', Graph)
    backend = backend_module.OptimizedBackend({'model': {'checkpoint': '/unused'}})
    backend.model, _, _ = tiny_language_model(importlib.import_module(
        'lerobot.policies.qwen3_5_context_video_ki.modeling_qwen3_5_context_video_ki'))
    backend.model.state_projection = torch.nn.Linear(1, 1)
    backend.device = torch.device('cpu')
    backend.decode_runtime.capacity = 20
    backend.language_ids, backend.subtask = (9,), 'previous'
    prefix = torch.ones(1, 3), object(), torch.ones(1, 5), torch.zeros(1, 1)
    original = Graph(None, prefix, 20)
    backend.decode_runtime.idle.append(original)
    def start_batch():
        refresh = backend._decode_language(None, [], [], prefix, submitted=time.perf_counter())
        next(refresh)  # prefill boundary
        next(refresh)  # four ongoing tokens
        return refresh

    first = start_batch()
    second = start_batch()
    assert backend.decode_runtime.idle == []
    first.close()
    assert backend.decode_runtime.idle == [original]
    second.close()
    assert len(backend.decode_runtime.idle) == 2
    assert backend.decode_runtime.idle[1] is not original
    next_graph = backend.decode_runtime.idle[-1]
    third = start_batch()
    next_graph.invalid = True
    with pytest.raises(ValueError, match='vocabulary'):
        next(third)
    assert backend.decode_runtime.idle == [original]
    assert backend.language_ids == (9,) and backend.subtask == 'previous'

    eager, reason = backend.decode_runtime.acquire(backend.model, prefix, 16)
    assert isinstance(eager, decode.EagerDecode) and 'capacity' in reason


@pytest.mark.usefixtures('isolated_vendor')
def test_optional_language_calibration_failure_preserves_original_decoder(monkeypatch):
    pytest.importorskip('torch')
    pytest.importorskip('transformers')
    from rc_qwen35_history.a2.backend import OptimizedBackend
    from rc_qwen35_history.backend import HistoryBackend

    backend = OptimizedBackend({'model': {'checkpoint': '/unused'}, 'inference': {'generate_language': ['Subtask']}})
    monkeypatch.setattr(HistoryBackend, 'warmup', lambda b: setattr(b, '_warmup_observation', object()))
    def unavailable(observation):
        raise RuntimeError('unsupported calibration kernel')
    monkeypatch.setattr(backend, '_warm_language', unavailable)
    backend.warmup()
    assert not backend.prefix_share_ready and not backend.decode_runtime.eager_valid
    assert not backend.decode_runtime.idle and backend.decode_runtime.capacity == 0
    assert backend._warmup_observation is None
    assert 'unsupported calibration kernel' in backend.monitor()['subtask_decode_graph_error']
