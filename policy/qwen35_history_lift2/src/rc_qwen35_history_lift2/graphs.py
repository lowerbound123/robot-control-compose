"""CUDA inference graphs derived from the public SageVLA-A2 deployment."""
import contextlib
import logging
import math
import torch
import torch.nn.functional as F
from lerobot.policies.sagevla_a2.modeling_sagevla_a2 import (
    CTX_TOKEN_END, CTX_TOKEN_START, OBS_STATE, PIXEL_VALUES_VIDEOS_KEY, VIDEO_GRID_THW_KEY,
    _flat_video_grid, _fp32_head, _inference_autocast, create_sinusoidal_pos_embedding, make_att_2d_masks,
)

GRAPH_TOLERANCE = 0.05


@torch.no_grad()
def euler_reference(model, num_steps, past_key_values, attention_mask, anchor, state, noise):
    """``sample_actions``' own Euler loop after the prefix stage (the eager path and the graphs' yardstick)."""
    dt = -1.0 / num_steps
    with _inference_autocast(model):
        x_t = noise.to(torch.float32)
        time_value = torch.tensor(1.0, dtype=torch.float32, device=x_t.device)
        while time_value >= -dt / 2:
            x_t = x_t + dt * model.denoise_step(state, attention_mask, past_key_values, anchor, x_t, time_value.expand(1))
            time_value = time_value + dt
    return x_t


class _StaticKVCache:
    """The two lists ``Qwen3_5Attention``'s ``use_cache=False`` branch reads, over static buffers."""

    def __init__(self, key_cache, value_cache):
        self.key_cache = key_cache
        self.value_cache = value_cache


@contextlib.contextmanager
def _expert_attention(expert, implementation):
    """Temporarily switch the expert's attention kernel (every layer shares its config)."""
    previous = expert.config._attn_implementation
    expert.config._attn_implementation = implementation
    try:
        yield
    finally:
        expert.config._attn_implementation = previous


def _graph_autocast():
    # Weight-cast caching must be off while capturing under autocast.
    return torch.autocast(device_type="cuda", dtype=torch.bfloat16, cache_enabled=False)


class FlowSampler:
    """The expert's Euler loop against a prefilled cache as one CUDA graph.

    Mirrors ``SageVLAA2.sample_actions`` after the prefix stage, made capturable:

    * the prefix K/V of the full-attention layers are copied, left-padded, into
      ``[1, kv_heads, max_prefix_len, head_dim]`` buffers; padded keys get the additive mask value, so they
      carry exactly zero attention weight and one capture serves every prefix length;
    * the expert layers are called directly instead of through ``Qwen3_5TextModel.forward``, whose
      linear-attention mask helper branches on a GPU tensor (a host sync, illegal while capturing);
    * the suffix block mask and the Euler times are precomputed, so the graph holds no host-to-device copies.
    """

    def __init__(self, model, *, num_steps, max_prefix_len):
        self.model, self.expert = model, model.action_expert
        self.num_steps, self.max_prefix_len = num_steps, max_prefix_len
        config = model.config
        device = model.action_out_proj.weight.device
        self.dtype = next(self.expert.parameters()).dtype
        self.full_layers = [i for i, layer in enumerate(self.expert.layers) if layer.layer_type == "full_attention"]
        attention = self.expert.layers[self.full_layers[0]].self_attn
        shape = (1, attention.config.num_key_value_heads, max_prefix_len, attention.head_dim)
        key_cache, value_cache = [None] * len(self.expert.layers), [None] * len(self.expert.layers)
        for index in self.full_layers:
            key_cache[index] = torch.zeros(shape, dtype=self.dtype, device=device)
            value_cache[index] = torch.zeros_like(key_cache[index])
        self.cache = _StaticKVCache(key_cache, value_cache)
        self.prefix_mask = torch.zeros((1, max_prefix_len), dtype=torch.bool, device=device)
        self.anchor = torch.zeros((4, 1, 1), dtype=torch.long, device=device)
        self.state = torch.zeros((1, config.max_state_dim), dtype=torch.float32, device=device)
        self.noise = torch.zeros((1, config.chunk_size, config.max_action_dim), dtype=torch.float32, device=device)
        self.output = torch.zeros_like(self.noise)
        suffix_len = config.chunk_size + 1
        self.suffix_offsets = torch.arange(1, suffix_len + 1, device=device)
        block = torch.tensor([1, 1] + [0] * (config.chunk_size - 1), dtype=torch.long, device=device)
        self.suffix_2d = make_att_2d_masks(torch.ones((1, suffix_len), dtype=torch.bool, device=device), block[None])
        # The same float32 time sequence ``sample_actions`` walks, as Python floats.
        self.dt = -1.0 / num_steps
        self.times, time_value = [], torch.tensor(1.0, dtype=torch.float32)
        while time_value >= -self.dt / 2:
            self.times.append(float(time_value))
            time_value = time_value + self.dt
        self.graph = None

    def load(self, past_key_values, attention_mask, anchor, state):
        """Copy one prefix stage's outputs into the static buffers; False if it does not fit."""
        prefix_len = attention_mask.shape[1]
        if prefix_len > self.max_prefix_len:
            return False
        start = self.max_prefix_len - prefix_len
        for index in self.full_layers:
            for buffer, source in ((self.cache.key_cache[index], past_key_values.key_cache[index]),
                                   (self.cache.value_cache[index], past_key_values.value_cache[index])):
                buffer[:, :, :start].zero_()
                buffer[:, :, start:].copy_(source)
        self.prefix_mask[:, :start] = False
        self.prefix_mask[:, start:].copy_(attention_mask)
        self.anchor.copy_(anchor)
        self.state.copy_(state.to(torch.float32))
        return True

    def _velocity(self, x_t, timestep, attention_mask, position_embeddings):
        model = self.model
        state_emb = model.state_proj(self.state.to(model.state_proj.weight.dtype))
        time_emb = create_sinusoidal_pos_embedding(
            timestep, model.action_in_proj.out_features, min_period=model.config.min_period,
            max_period=model.config.max_period, device=timestep.device,
        ).to(model.action_in_proj.weight.dtype)
        action_emb = model.action_in_proj(x_t.to(model.action_in_proj.weight.dtype))
        action_time_emb = torch.cat((action_emb, time_emb[:, None, :].expand_as(action_emb)), dim=2)
        action_time_emb = model.action_time_mlp_out(F.silu(model.action_time_mlp_in(action_time_emb)))
        hidden = torch.cat((state_emb[:, None, :], action_time_emb), dim=1).to(self.dtype)
        for layer in self.expert.layers:
            if layer.layer_type == "linear_attention":
                hidden = layer(hidden, position_embeddings=position_embeddings, attention_mask=None)
            else:
                hidden = layer(hidden, position_embeddings=position_embeddings, attention_mask=attention_mask,
                               past_key_values=self.cache, use_cache=False)
        return _fp32_head(model.action_out_proj, self.expert.norm(hidden)[:, -model.config.chunk_size :])

    def _run(self):
        suffix_len = self.suffix_2d.shape[1]
        prefix_2d = self.prefix_mask[:, None, :].expand(1, suffix_len, self.max_prefix_len)
        attention_mask = self.model._additive_mask(torch.cat((prefix_2d, self.suffix_2d), dim=2)).to(self.dtype)
        position_ids = self.anchor + self.suffix_offsets
        hidden_like = torch.empty((1, suffix_len, 1), dtype=self.dtype, device=position_ids.device)
        position_embeddings = self.expert.rotary_emb(hidden_like, position_ids[1:])
        x_t = self.noise
        for time_value in self.times:
            timestep = torch.full((1,), time_value, dtype=torch.float32, device=x_t.device)
            x_t = x_t + self.dt * self._velocity(x_t, timestep, attention_mask, position_embeddings)
        self.output.copy_(x_t)

    @torch.no_grad()
    def capture(self):
        stream = torch.cuda.Stream()
        stream.wait_stream(torch.cuda.current_stream())
        with torch.cuda.stream(stream), _graph_autocast(), _expert_attention(self.expert, "sdpa"):
            for _ in range(2):  # autotuning and lazy init happen outside the graph
                self._run()
        torch.cuda.current_stream().wait_stream(stream)
        graph = torch.cuda.CUDAGraph()
        with torch.cuda.graph(graph), _graph_autocast(), _expert_attention(self.expert, "sdpa"):
            self._run()
        self.graph = graph

    @torch.no_grad()
    def replay(self):
        self.graph.replay()
        return self.output.clone()

    def sample(self, past_key_values, attention_mask, anchor, state):
        """One normalized ``[1, chunk_size, max_action_dim]`` chunk, through the fastest valid path."""
        if self.load(past_key_values, attention_mask, anchor, state):
            self.noise.normal_()
            return self.replay()
        logging.warning("prefix of %d tokens exceeds the graph's %d; eager denoise", attention_mask.shape[1],
                        self.max_prefix_len)
        noise = self.model.sample_noise(tuple(self.noise.shape), self.noise.device)
        return euler_reference(self.model, self.num_steps, past_key_values, attention_mask, anchor, state, noise)


class _KVWriter:
    """The ``past_key_values.update`` the full-attention layers call during prefill, into static buffers."""

    def __init__(self, key_cache, value_cache):
        self.key_cache, self.value_cache = key_cache, value_cache

    def update(self, key_states, value_states, layer_idx, cache_kwargs=None):
        self.key_cache[layer_idx].copy_(key_states)
        self.value_cache[layer_idx].copy_(value_states)
        return key_states, value_states


class PrefixGraph:
    """The action-only prefix stage (ViT + LM prefill) as CUDA graphs writing a ``FlowSampler``'s K/V.

    Mirrors ``_prefix_stage`` -> ``_prefill_generation`` -> ``embed_inputs`` for one row, with everything that
    host-syncs moved out of the graph: the semantic-prefix cut, the placeholder positions and ``get_rope_index``
    run on the CPU in ``prepare``; the ViT's per-grid constants are computed once per grid; placeholders are
    filled with ``index_copy``.  The prompt is RIGHT-padded: every layer is causal, so tokens after the prompt
    cannot reach it, and the sampler's prefix mask hides their keys.  One graph per vision layout (the history
    ramp walks through a handful, full history is one); the graphs share a memory pool.
    """

    def __init__(self, model, sampler):
        self.model, self.sampler = model, sampler
        self.language = model.qwen.model.language_model
        self.visual = model.qwen.model.visual
        self.max_prefix_len = sampler.max_prefix_len
        self.layers = list(self.language.layers[: self.language.config.num_hidden_layers])
        self.writer = _KVWriter(sampler.cache.key_cache, sampler.cache.value_cache)
        device = sampler.prefix_mask.device
        self.ids = torch.zeros((1, self.max_prefix_len), dtype=torch.long, device=device)
        self.positions = torch.zeros((4, 1, self.max_prefix_len), dtype=torch.long, device=device)
        self.graphs, self.pool = {}, None

    def prepare(self, model_input):
        """CPU half of one replan: the row's prefix ids, positions, anchor and placeholder slots."""
        model = self.model
        ids = torch.tensor(model._extract_semantic_prefix(
            torch.as_tensor(model_input["observation.input_ids"]).long(),
            torch.as_tensor(model_input["observation.attention_mask"]).bool(),
            mode_token=model.special_tokens.action_image,
        ))
        marker = (ids >= CTX_TOKEN_START) & (ids < CTX_TOKEN_END)
        safe_ids = ids.masked_fill(marker, 0)
        image_grid = torch.as_tensor(model_input["observation.image_grid_thw"]).long().reshape(-1, 3)
        video_grid = _flat_video_grid(model_input.get(VIDEO_GRID_THW_KEY))
        positions, rope_deltas = model._build_position_ids(
            safe_ids[None], image_grid, torch.ones((1, len(ids)), dtype=torch.bool), video_grid_thw=video_grid
        )
        slots = {
            "image": (safe_ids == int(model.qwen.config.image_token_id)).nonzero().flatten(),
            "video": (safe_ids == int(model.qwen.config.video_token_id)).nonzero().flatten(),
            "state": (safe_ids == model.special_tokens.learned_state).nonzero().flatten(),
            "marker": marker.nonzero().flatten(),
        }
        prefix_len = len(ids)
        pixels = torch.as_tensor(model_input["observation.pixel_values"])
        videos = model_input.get(PIXEL_VALUES_VIDEOS_KEY) if video_grid is not None else None
        return {
            "key": (tuple(map(tuple, image_grid.tolist())),
                    () if video_grid is None else tuple(map(tuple, video_grid.tolist())), len(slots["marker"])),
            "prefix_len": prefix_len, "ids": safe_ids, "positions": positions, "slots": slots,
            "marker_index": ids[marker] - CTX_TOKEN_START,
            "anchor": torch.cat((torch.full((1, 1, 1), prefix_len - 1),
                                 (prefix_len - 1 + rope_deltas[:, 0]).view(1, 1, 1).expand(3, 1, 1)), dim=0),
            "image_grid": image_grid, "video_grid": video_grid,
            "pixels": pixels.reshape(-1, pixels.shape[-1]),
            "videos": None if videos is None else torch.as_tensor(videos).reshape(-1, pixels.shape[-1]),
            # make_batch rounds the state through bf16 before the projection; so does this.
            "state": torch.as_tensor(model_input[OBS_STATE]).to(torch.bfloat16).float()[None],
        }

    def _vision_constants(self, grid):
        """What ``Qwen3_5VisionModel.forward`` derives from a fixed grid, computed once."""
        grid_device = grid.to(self.ids.device)
        pos_embeds = self.visual.fast_pos_embed_interpolate(grid_device)
        rotary = self.visual.rot_pos_emb(grid_device).reshape(pos_embeds.shape[0], -1)
        emb = torch.cat((rotary, rotary), dim=-1)
        # The SDPA branch only reads per-slice lengths off cu_seqlens; a CPU copy keeps ``.tolist()`` off device.
        cu_seqlens = F.pad(torch.repeat_interleave(grid[:, 1] * grid[:, 2], grid[:, 0]).cumsum(0, dtype=torch.int32),
                           (1, 0))
        return {"pos_embeds": pos_embeds, "position_embeddings": (emb.cos(), emb.sin()), "cu_seqlens": cu_seqlens}

    def _vision(self, pixels, constants):
        hidden = self.visual.patch_embed(pixels.type(self.visual.dtype)) + constants["pos_embeds"]
        for block in self.visual.blocks:
            hidden = block(hidden, cu_seqlens=constants["cu_seqlens"], position_embeddings=constants["position_embeddings"])
        return self.visual.merger(hidden)

    def _run(self, entry):
        model, slots = self.model, entry["slots"]
        embeds = model.qwen.get_input_embeddings()(self.ids)[0]
        if "marker" in slots:
            embeds = embeds.index_copy(0, slots["marker"], model.context_marker_embeddings(entry["marker_index"]).to(embeds.dtype))
        embeds = embeds.index_copy(0, slots["image"], self._vision(entry["pixels"], entry["image"]).to(embeds.dtype))
        if "video" in slots:
            embeds = embeds.index_copy(0, slots["video"], self._vision(entry["videos"], entry["video"]).to(embeds.dtype))
        state = model.state_projection(self.sampler.state.to(model.state_projection.weight.dtype))
        hidden = embeds.index_copy(0, slots["state"], state.to(embeds.dtype))[None]
        position_embeddings = self.language.rotary_emb(hidden, self.positions[1:])
        for layer in self.layers:
            if layer.layer_type == "linear_attention":
                hidden = layer(hidden, position_embeddings=position_embeddings, attention_mask=None)
            else:  # causal SDPA over the padded row: real tokens never see the pads
                hidden = layer(hidden, position_embeddings=position_embeddings, attention_mask=None,
                               past_key_values=self.writer, use_cache=True)

    def load(self, prepared):
        """Copy a prepared row into the static buffers; the graph entry, or None if no graph fits."""
        entry, prefix_len = self.graphs.get(prepared["key"]), prepared["prefix_len"]
        if entry is None or prefix_len > self.max_prefix_len:
            return None
        ids = torch.zeros((1, self.max_prefix_len), dtype=torch.long)
        ids[0, :prefix_len] = prepared["ids"]
        positions = torch.zeros((4, 1, self.max_prefix_len), dtype=torch.long)
        positions[:, :, :prefix_len] = prepared["positions"]
        self.ids.copy_(ids)
        self.positions.copy_(positions)
        for name, index in prepared["slots"].items():
            if name in entry["slots"]:
                entry["slots"][name].copy_(index)
        if "marker" in entry["slots"]:
            entry["marker_index"].copy_(prepared["marker_index"])
        entry["pixels"].copy_(prepared["pixels"])
        if entry["videos"] is not None:
            entry["videos"].copy_(prepared["videos"])
        self.sampler.prefix_mask.zero_()
        self.sampler.prefix_mask[:, :prefix_len] = True
        self.sampler.anchor.copy_(prepared["anchor"])
        self.sampler.state.copy_(prepared["state"])
        return entry

    @torch.no_grad()
    def capture(self, prepared):
        """Allocate one layout's buffers, warm it up on a side stream and capture it."""
        device, vision_dtype = self.ids.device, self.visual.dtype
        slots = {name: torch.zeros_like(index, device=device) for name, index in prepared["slots"].items() if index.numel()}
        with _graph_autocast():
            entry = {
                "slots": slots,
                "marker_index": torch.zeros_like(prepared["marker_index"], device=device),
                "pixels": torch.zeros(prepared["pixels"].shape, dtype=vision_dtype, device=device),
                "videos": None if "video" not in slots else torch.zeros(prepared["videos"].shape, dtype=vision_dtype, device=device),
                "image": self._vision_constants(prepared["image_grid"]),
                "video": None if "video" not in slots else self._vision_constants(prepared["video_grid"]),
            }
        self.graphs[prepared["key"]] = entry
        self.load(prepared)
        stream = torch.cuda.Stream()
        stream.wait_stream(torch.cuda.current_stream())
        with torch.cuda.stream(stream), _graph_autocast():
            for _ in range(2):
                self._run(entry)
        torch.cuda.current_stream().wait_stream(stream)
        self.pool = self.pool or torch.cuda.graph_pool_handle()
        graph = torch.cuda.CUDAGraph()
        try:
            with torch.cuda.graph(graph, pool=self.pool), _graph_autocast():
                self._run(entry)
        except Exception:
            del self.graphs[prepared["key"]]
            raise
        entry["graph"] = graph

    def run(self, prepared):
        """Replay the layout's graph into the sampler's buffers; False when the eager stage must run."""
        entry = self.load(prepared)
        if entry is None or "graph" not in entry:
            return False
        entry["graph"].replay()
        return True


def capture_prefix_graphs(model, sampler, model_inputs, *, eager_prefix):
    """One ``PrefixGraph`` layout per distinct vision layout, each checked against the eager ``_prefix_stage``
    on one noise draw; a layout outside ``GRAPH_TOLERANCE`` stays eager.  None when no layout survives."""
    prefix_graph = PrefixGraph(model, sampler)
    seen = set()
    for model_input in model_inputs:
        prepared = prefix_graph.prepare(model_input)
        key = prepared["key"]
        if key in seen or prepared["prefix_len"] > sampler.max_prefix_len:
            continue
        seen.add(key)
        try:
            prefix_graph.capture(prepared)
            past_key_values, attention_mask, anchor, state = eager_prefix(model_input)
            noise = torch.randn_like(sampler.noise)
            sampler.load(past_key_values, attention_mask, anchor, state)
            sampler.noise.copy_(noise)
            eager_chunk = sampler.replay()
            prefix_graph.run(prepared)
            sampler.noise.copy_(noise)
            diff = float((sampler.replay() - eager_chunk).abs().max())
        except Exception:  # noqa: BLE001 -- capture support varies with the kernels installed
            logging.exception("prefix graph capture failed for layout %s; it stays eager", key)
            prefix_graph.graphs.pop(key, None)
            continue
        logging.info("prefix graph %s: %d tokens | chunk max |diff| %.2e", key[1] or "no clip", prepared["prefix_len"], diff)
        if not math.isfinite(diff) or diff > GRAPH_TOLERANCE:
            prefix_graph.graphs.pop(key, None)
    return prefix_graph if prefix_graph.graphs else None
