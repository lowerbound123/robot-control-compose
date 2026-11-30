"""History actions conditioned on the latest complete language segment."""
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
import logging
import time

import torch

from rc_qwen35_history.backend import HistoryBackend
from rc_qwen35_history.configuration import LANGUAGE_FIELDS
from rc_qwen35_history.prefix import encode_vision, prompt_layout, semantic_prompt, vision_constants

from .decode import (
    DecodeGraph, DecodeRuntime, EagerDecode, PrefixSnapshot, ReferenceDecode,
    calibration_tokens, decode_batches, fork_prefix,
)

LOG = logging.getLogger(__name__)
PREFIX_STAGES = ('action_camera_ms', 'action_history_video_ms', 'action_lm_prefill_ms')
EMPTY_SUBTASK_TIMINGS = dict(subtask_ms=0., subtask_queue_ms=0., subtask_prepare_ms=0.,
                             subtask_prefill_ms=0., subtask_decode_ms=0., subtask_post_ms=0.,
                             subtask_prefix_shared=0, subtask_decode_graph_replays=0, subtask_decode_batches=0)


@contextmanager
def _timed_slice(cuda, samples):
    if cuda:
        start, end = (torch.cuda.Event(enable_timing=True) for _ in range(2))
        start.record()
        yield
        end.record()
        samples.append((start, end))
    else:
        start = time.perf_counter()
        yield
        samples.append((time.perf_counter() - start) * 1000)


@dataclass
class PrefixObservation:
    state: torch.Tensor
    image_grid: torch.Tensor
    video_grid: torch.Tensor | None
    images: torch.Tensor
    video: torch.Tensor | None


class OptimizedBackend(HistoryBackend):
    capture_refresh = False

    def __init__(self, config, **kwargs):
        super().__init__(config, **kwargs)
        self._clear_language()
        self._vision_layouts = {}
        self.decode_runtime = DecodeRuntime()
        self.prefix_share_ready = False
        self._warmup_observation = None
        self._warming = False
        self._stage_samples = None
        self._monitor_update(**EMPTY_SUBTASK_TIMINGS, subtask_decode_graph_ready=0,
                             subtask_decode_graph_error='', subtask_prefix_ready=0, subtask_prefix_error='')

    def _load_policy(self, policy_type, config):
        from .checkpoint import load_single_checkpoint
        loaded = load_single_checkpoint(self.checkpoint, policy_type, config, self.device)
        if loaded is not None:
            self._monitor_update(checkpoint_load_path='single_checkpoint')
            return loaded
        self._monitor_update(checkpoint_load_path='legacy')
        return super()._load_policy(policy_type, config)

    def load(self):
        self._vision_layouts.clear()
        super().load()
        self.processor.batch_uint8_history = True
        self.model.qwen.model.visual.batch_equal_slices = True

    def build_input(self, qpos, images, instruction, contexts):
        observation = (qpos, images, instruction, contexts)
        if self._warming:
            self._warmup_observation = observation
        # With an empty cache the action prompt must announce only actions.
        self._cold_observation = observation if self.capture_refresh and not self.language_ids else None
        return super().build_input(*observation, generate=self.generate_language if self.language_ids else ())

    def _time_stage(self, name):
        if self._stage_samples is None:
            return nullcontext()
        return _timed_slice(self.device.type == 'cuda', self._stage_samples[name])

    def predict(self, *args, **kwargs):
        samples = {key: [] for key in PREFIX_STAGES}
        self._stage_samples = samples
        try:
            result, timings = super().predict(*args, **kwargs)
        finally:
            self._stage_samples = None
        # HistoryBackend has already synchronized the prefix and denoise. Reading
        # these events here adds no synchronization inside the model pipeline.
        for name, intervals in samples.items():
            timings[name] = (sum(a.elapsed_time(b) for a, b in intervals)
                             if self.device.type == 'cuda' else sum(intervals))
        return result, timings

    def _encode_view(self, name, pixels, grid):
        visual = self.model.qwen.model.visual
        key = tuple(map(tuple, grid.tolist()))
        cached = self._vision_layouts.get(name)
        if cached is None or cached[0] != key:
            cached = (key, vision_constants(visual, grid))
            self._vision_layouts[name] = cached
        pixels = torch.as_tensor(pixels)
        pixels = pixels.reshape(-1, pixels.shape[-1]).to(self.device, dtype=torch.bfloat16, non_blocking=True)
        return encode_vision(visual, pixels, cached[1])

    def _prefill(self, observation, ids, *, opened=None):
        model = self.model
        layout = prompt_layout(model, ids, observation.image_grid, observation.video_grid)
        snapshot = None
        if opened is not None and ids[:len(opened)] == opened:
            # Both layouts use this observation's identical visual/state tensors.
            branch = prompt_layout(model, opened, observation.image_grid, observation.video_grid)
            if (torch.equal(branch['positions'], layout['positions'][..., :len(opened)])
                    and torch.equal(branch['deltas'], layout['deltas'])
                    and all(torch.equal(branch['slots'][k], v) for k, v in layout['slots'].items())):
                snapshot = PrefixSnapshot(model.qwen.model.language_model.config, len(opened))
        device = self.device
        with self._time_stage('action_lm_prefill_ms'):
            embeds = model.qwen.get_input_embeddings()(layout['ids'].to(device, non_blocking=True))
            slots = layout['slots']

            def fill(name, values):
                embeds.index_copy_(0, slots[name].to(device, non_blocking=True), values.to(embeds.dtype))

            if slots['marker'].numel():
                fill('marker', model.context_marker_embeddings(layout['marker_index'].to(device, non_blocking=True)))
            fill('image', observation.images)
            if observation.video is not None:
                fill('video', observation.video)
            fill('state', model.state_projection(observation.state.to(model.state_projection.weight.dtype)))

            positions = layout['positions'].to(device, non_blocking=True)
            mask = torch.ones((1, len(ids)), dtype=torch.bool, device=device)
            cache_args = {}
            if snapshot is not None:
                action_cache = type(snapshot.cache)(model.qwen.model.language_model.config)
                action_cache.a2_prefix_snapshot = snapshot
                cache_args['past_key_values'] = action_cache
            output = model.qwen.model.language_model(
                inputs_embeds=embeds[None], attention_mask=mask, position_ids=positions,
                cache_position=torch.arange(len(ids), device=device), use_cache=True, return_dict=True, **cache_args)
            if output.past_key_values is None:
                raise RuntimeError('Qwen3.5 did not return a KV cache during prefill')
            deltas = layout['deltas'].to(device, non_blocking=True)
            branch_prefix = None
            if snapshot is not None:
                del action_cache.a2_prefix_snapshot
                branch_prefix = snapshot.finish(output, mask, deltas)
            return (output.last_hidden_state[:, -1], output.past_key_values, mask, deltas), branch_prefix

    def _encode_observation(self, model_input):
        from lerobot.policies.qwen3_5_context_video_ki.modeling_qwen3_5_context_video_ki import (
            PIXEL_VALUES_VIDEOS_KEY, VIDEO_GRID_THW_KEY, _flat_video_grid,
        )
        image_grid = torch.as_tensor(model_input['observation.image_grid_thw']).long().reshape(-1, 3)
        video_grid = _flat_video_grid(model_input.get(VIDEO_GRID_THW_KEY))
        state = torch.as_tensor(model_input['observation.state'])
        if state.shape != (self.model.config.max_state_dim,):
            raise ValueError('state does not match the configured prefix projection')
        state = state[None].to(self.device, dtype=torch.bfloat16, non_blocking=True)
        with self._time_stage('action_camera_ms'):
            images = self._encode_view('image', model_input['observation.pixel_values'], image_grid)
        video = None
        if video_grid is not None:
            with self._time_stage('action_history_video_ms'):
                video = self._encode_view('video', model_input[PIXEL_VALUES_VIDEOS_KEY], video_grid)
        return PrefixObservation(state, image_grid, video_grid, images, video)

    @torch.no_grad()
    def eager_prefix(self, model_input):
        from lerobot.policies.qwen3_5_context_video_ki.modeling_qwen3_5_context_video_ki import _inference_autocast
        model = self.model
        prompt = semantic_prompt(model, model_input)
        opened = None
        with _inference_autocast(model):
            observation = self._encode_observation(model_input)
            if self.capture_refresh:
                forced = model._language_request(model_input, 1)[0][0]
                if self.language_ids and self.prefix_share_ready:
                    opened = [*prompt, model.special_tokens.subtask_start, *forced]
            action_ids = prompt
            if self.language_ids:
                action_ids = [*prompt, model.special_tokens.subtask_start, *self.language_ids,
                              model.special_tokens.subtask_end]
            if opened is None:
                action, branch = self._prefill(observation, action_ids)
            else:
                action, branch = self._fork_action(observation, action_ids, opened)
            _, kv, mask, deltas = action
            if self.capture_refresh:
                self._refresh = (None if branch is not None else observation, prompt, forced,
                                 self._cold_observation, branch)
                self._cold_observation = None
            anchor = model._cache_tail_positions(mask, deltas)
        self._pending_subtask = self.subtask
        return kv, mask, anchor, observation.state.float()

    def _fork_action(self, observation, action_ids, opened):
        try:
            return self._prefill(observation, action_ids, opened=opened)
        except Exception as exc:
            self.prefix_share_ready = False
            self._monitor_update(subtask_prefix_ready=0, subtask_prefix_error=str(exc)[:512])
            LOG.warning('A2 prefix snapshot unavailable: %s', exc)
        # Release the failed snapshot's traceback before retrying the original action.
        return self._prefill(observation, action_ids)

    @torch.no_grad()
    def warmup(self):
        self._warming = bool(self.generate_language)
        self.decode_runtime = DecodeRuntime()
        self.prefix_share_ready = False
        try:
            super().warmup()
            if self._warmup_observation is not None:
                try:
                    self._warm_language(self._warmup_observation)
                except Exception as exc:
                    # Calibration is optional. A failure in its reference pass must
                    # preserve ordinary actions and the original background decoder.
                    self.prefix_share_ready = False
                    self.decode_runtime = DecodeRuntime()
                    self.decode_runtime.eager_valid = False
                    self.decode_runtime.graph_error = f'language warmup: {exc}'[:512]
                    self._monitor_update(subtask_prefix_ready=0, subtask_decode_graph_ready=0,
                                         subtask_decode_eager_valid=0,
                                         subtask_decode_graph_error=self.decode_runtime.graph_error)
                    LOG.warning('A2 language calibration unavailable: %s', exc)
        finally:
            self._warming = False
            self._warmup_observation = None

    def _warm_language(self, raw):
        from lerobot.policies.qwen3_5_context_video_ki.modeling_qwen3_5_context_video_ki import _inference_autocast
        model, runtime = self.model, self.decode_runtime
        inputs = super().build_input(*raw, generate=self.generate_language)
        forced = model._language_request(inputs, 1)[0][0]
        opened = [*semantic_prompt(model, inputs), model.special_tokens.subtask_start, *forced]
        with _inference_autocast(model):
            observation = self._encode_observation(inputs)
            prefix, _ = self._prefill(observation, opened)
            expected = calibration_tokens(ReferenceDecode(model, fork_prefix(prefix)), model)
            try:
                runtime.eager_valid = calibration_tokens(EagerDecode(model, fork_prefix(prefix)), model) == expected
            except Exception as exc:
                runtime.eager_valid = False
                LOG.warning('A2 eager decode fast path unavailable: %s', exc)
            closed = [*opened, *expected]
            if closed[-1] != model.special_tokens.subtask_end:
                closed.append(model.special_tokens.subtask_end)
            try:
                branch = self._prefill(observation, closed, opened=opened)[1]
                decoder = EagerDecode if runtime.eager_valid else ReferenceDecode
                self.prefix_share_ready = (branch is not None and
                                           calibration_tokens(decoder(model, fork_prefix(branch)), model) == expected)
                if not self.prefix_share_ready:
                    raise ValueError('shared prefix changed greedy tokens or failed layout check')
            except Exception as exc:
                self.prefix_share_ready = False
                self._monitor_update(subtask_prefix_error=str(exc)[:512])
                LOG.warning('A2 prefix sharing disabled: %s', exc)
            if self.config['inference']['use_cuda_graph']:
                try:
                    longest = max(len(opened), model.config.max_prompt_tokens + len(forced) + 1)
                    capacity = longest + model.config.max_subtask_tokens + 1
                    graph = DecodeGraph(model, prefix, capacity)
                    graph.load(prefix)
                    if calibration_tokens(graph, model) != expected:
                        raise ValueError('single-token graph changed greedy tokens')
                    if self.prefix_share_ready:
                        # Validate the combined path as well as each optimization separately.
                        graph.load(branch)
                        if calibration_tokens(graph, model) != expected:
                            raise ValueError('single-token graph changed tokens from the shared prefix')
                    runtime.idle.append(graph)
                    runtime.capacity = capacity
                except Exception as exc:
                    runtime.graph_error = str(exc)[:512]
                    LOG.warning('A2 decode graph disabled: %s', exc)
            self._monitor_update(subtask_prefix_ready=int(self.prefix_share_ready),
                                 subtask_decode_graph_ready=int(bool(runtime.capacity)),
                                 subtask_decode_graph_error=runtime.graph_error,
                                 subtask_decode_eager_valid=int(runtime.eager_valid))

    def graph_prefix_capacity(self, observed):
        # Our warmup uses a cold action-only prompt; reserve room for a completed language segment.
        capacity = super().graph_prefix_capacity(observed)
        return capacity + self.model_config.max_subtask_tokens if self.generate_language else capacity

    def refresh_language(self):
        refresh, self._refresh = self._refresh, None
        if refresh is None:
            raise RuntimeError('language refresh has no action observation')
        return self._decode_language(*refresh, submitted=time.perf_counter())

    def _decode_language(self, prepared, prompt, forced, cold_observation, branch, *, submitted):
        started = time.perf_counter()
        prepare_ms = 0.
        prefill, decode = [], []
        cuda = self.device.type == 'cuda'
        from lerobot.policies.qwen3_5_context_video.tokenization_qwen3_5_context_video import parse_language_segment
        from lerobot.policies.qwen3_5_context_video_ki.modeling_qwen3_5_context_video_ki import _inference_autocast
        model = self.model
        if cold_observation is not None:
            # The cold action prompt had a different Output header. Build the language
            # header on the worker after the action, keeping the pooled vision tensors.
            inputs = super().build_input(*cold_observation, generate=self.generate_language)
            prompt = semantic_prompt(model, inputs)
            forced = model._language_request(inputs, 1)[0][0]
            del inputs, cold_observation
            prepare_ms = (time.perf_counter() - started) * 1000
            yield
        shared = branch is not None
        if shared:
            prefix = branch
        else:
            with _timed_slice(cuda, prefill), torch.no_grad(), _inference_autocast(model):
                prefix, _ = self._prefill(prepared, [*prompt, model.special_tokens.subtask_start, *forced])
        del prepared, branch
        yield
        budget = model.config.max_subtask_tokens + 1
        with torch.no_grad(), _inference_autocast(model):
            runner, fallback = self.decode_runtime.acquire(model, prefix, budget)
        if fallback:
            self._monitor_update(subtask_decode_graph_error=fallback)
        del prefix
        tokens = list(forced)
        graph_steps = 0

        def batch(count):
            nonlocal graph_steps
            with _timed_slice(cuda, decode), torch.no_grad(), _inference_autocast(model):
                ids = runner.run(count)
            if isinstance(runner, DecodeGraph):
                graph_steps += count
            # The end event is recorded before this blocking D2H. It and all
            # earlier slices on the worker stream are ready when the copy returns.
            with torch.profiler.record_function('a2.decode.readback'):
                return ids.tolist()

        try:
            yield from decode_batches(batch, budget, model.special_tokens.subtask_end, model.vocab_size, tokens)
        except Exception:
            # A failing replay must not return a damaged workspace to a different session.
            runner = None
            raise
        finally:
            if isinstance(runner, DecodeGraph):
                self.decode_runtime.idle.append(runner)
        if cuda:
            prefill_ms = sum(a.elapsed_time(b) for a, b in prefill)
            decode_ms = sum(a.elapsed_time(b) for a, b in decode)
        else:
            prefill_ms, decode_ms = sum(prefill), sum(decode)
        post_started = time.perf_counter()
        fields = parse_language_segment(model.decode_subtasks([torch.tensor(tokens)])[0])
        language = {name.lower(): fields.get(name, '')[:512] if name in self.generate_language else ''
                    for name in LANGUAGE_FIELDS}
        self.language_ids = tuple(tokens)
        self.subtask = language['subtask']
        finished = time.perf_counter()
        self._monitor_update(**language, subtask_ms=(finished - submitted) * 1000,
                             subtask_queue_ms=(started - submitted) * 1000, subtask_prepare_ms=prepare_ms,
                             subtask_prefill_ms=prefill_ms, subtask_decode_ms=decode_ms,
                             subtask_post_ms=(finished - post_started) * 1000,
                             subtask_prefix_shared=int(shared), subtask_decode_batches=len(decode),
                             subtask_decode_graph_replays=graph_steps, subtask_decode_graph_error=fallback)

    def _clear_language(self):
        self.language_ids = ()
        self.subtask = ''
        self._cold_observation = self._refresh = None
        self._monitor_update(memory='', scene='', subtask='')

    def reset_context(self):
        self._clear_language()
        super().reset_context()
        self._monitor_update(**EMPTY_SUBTASK_TIMINGS)

    def close(self):
        self.decode_runtime.idle.clear()
        self._vision_layouts.clear()
        self._clear_language()
        super().close()
