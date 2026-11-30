"""Single-row, unpadded A2 language continuation. All mutable state belongs to one refresh."""
import copy

import torch

BATCH_TOKENS = 4


def decode_batches(batch, budget, eos, vocab_size, tokens):
    """Yield the worker after each incomplete batch. Only commit tokens preceding the first EOS."""
    for offset in range(0, budget, BATCH_TOKENS):
        for token in batch(min(BATCH_TOKENS, budget - offset)):
            if not 0 <= token < vocab_size:
                raise ValueError('Generated token ids fall outside the model vocabulary')
            if token == eos:
                return
            tokens.append(token)
        if offset + BATCH_TOKENS < budget:
            yield
    raise RuntimeError('Generation did not emit subtask_end within its token budget')


def token_step(model, hidden, cache, position, delta, mask):
    chosen = model._greedy_subtask_tokens(hidden)
    valid = (chosen >= 0) & (chosen < model.vocab_size)
    result = torch.where(valid, chosen, -1)
    # EOS and the remainder of its batch only affect this disposable continuation.
    inputs = model.qwen.get_input_embeddings()(result.clamp_min(0))[:, None]
    vision = (position + delta).reshape(1, 1, 1).expand(3, 1, 1)
    positions = torch.cat((position.view(1, 1, 1), vision), dim=0)
    out = model.qwen.model.language_model(
        inputs_embeds=inputs, attention_mask=mask, position_ids=positions,
        past_key_values=cache, cache_position=position, use_cache=True, return_dict=True,
        a2_unpadded_decode=True)
    return result, out.last_hidden_state[:, -1]


class EagerDecode:
    def __init__(self, model, prefix):
        self.model = model
        self.hidden, self.cache, mask, self.delta = prefix
        self.position = torch.full((1,), mask.shape[1], device=mask.device, dtype=torch.long)

    def run(self, count):
        tokens = []
        for _ in range(count):
            token, self.hidden = token_step(self.model, self.hidden, self.cache, self.position, self.delta, None)
            self.position = self.position + 1
            tokens.append(token)
        return torch.cat(tokens)


class StaticDecodeCache:
    """Qwen's full-attention writes use indexed slots, linear layers update durable state tensors."""
    has_previous_state = True
    a2_static_decode = True

    def __init__(self, template, capacity):
        self.capacity = capacity
        def allocate(kv):
            if kv is not None:
                return kv.new_zeros((*kv.shape[:2], capacity, kv.shape[-1]))
        self.key_cache = [allocate(x) for x in template.key_cache]
        self.value_cache = [allocate(x) for x in template.value_cache]
        self.conv_states = [torch.empty_like(x) if x is not None else None for x in template.conv_states]
        self.recurrent_states = [torch.empty_like(x) if x is not None else None for x in template.recurrent_states]

    def load(self, source, length):
        for target_list, source_list in ((self.key_cache, source.key_cache), (self.value_cache, source.value_cache)):
            for target, tensor in zip(target_list, source_list, strict=True):
                if target is not None:
                    target[:, :, :length].copy_(tensor)
                    # Never expose prior sessions' stale/possibly nonfinite padding to SDPA.
                    target[:, :, length:].zero_()
        for target_list, source_list in ((self.conv_states, source.conv_states),
                                         (self.recurrent_states, source.recurrent_states)):
            for target, tensor in zip(target_list, source_list, strict=True):
                if target is not None:
                    target.copy_(tensor)

    def update(self, key, value, layer_idx, cache_kwargs):
        position = cache_kwargs['cache_position']
        keys, values = self.key_cache[layer_idx], self.value_cache[layer_idx]
        keys.index_copy_(2, position, key)
        values.index_copy_(2, position, value)
        return keys, values


class DecodeGraph:
    def __init__(self, model, prefix, capacity):
        hidden, cache, mask, deltas = prefix
        self.model = model
        self.cache = StaticDecodeCache(cache, capacity)
        self.hidden = torch.empty_like(hidden)
        self.delta = torch.empty_like(deltas)
        self.slots = torch.arange(capacity, device=mask.device)
        self.position = torch.zeros(1, dtype=torch.long, device=mask.device)
        self.slot = torch.zeros_like(self.position)
        self.tokens = self.position.new_empty(BATCH_TOKENS)
        self.load(prefix)
        stream = torch.cuda.Stream(device=mask.device)
        stream.wait_stream(torch.cuda.current_stream(mask.device))
        with torch.cuda.stream(stream), torch.autocast('cuda', dtype=torch.bfloat16, cache_enabled=False):
            for _ in range(2):
                self.load(prefix)
                self._step()
        torch.cuda.current_stream(mask.device).wait_stream(stream)
        self.load(prefix)
        self.graph = torch.cuda.CUDAGraph()
        with torch.cuda.graph(self.graph), torch.autocast('cuda', dtype=torch.bfloat16, cache_enabled=False):
            self._step()

    def load(self, prefix):
        hidden, cache, mask, delta = prefix
        length = mask.shape[1]
        self.cache.load(cache, length)
        self.hidden.copy_(hidden)
        self.delta.copy_(delta)
        self.position.fill_(length)
        self.slot.zero_()

    def _step(self):
        mask = (self.slots <= self.position).view(1, 1, 1, -1)
        token, hidden = token_step(self.model, self.hidden, self.cache, self.position, self.delta, mask)
        self.tokens.index_copy_(0, self.slot, token)
        self.slot.add_(1)
        self.position.add_(1)
        self.hidden.copy_(hidden)

    def run(self, count):
        self.slot.zero_()
        for _ in range(count):
            with torch.profiler.record_function('a2.decode.graph_step'):
                self.graph.replay()
        return self.tokens[:count]


class PrefixSnapshot:
    """Copy the linear-layer states at the open language boundary during the original action prefill."""
    def __init__(self, config, end):
        from transformers.models.qwen3_5.modeling_qwen3_5 import Qwen3_5DynamicCache
        self.end = end
        self.cache = Qwen3_5DynamicCache(config)

    def convolution(self, layer, projected):
        import torch.nn.functional as F
        tail = projected[..., max(0, self.end - layer.conv_kernel_size):self.end]
        self.cache.conv_states[layer.layer_idx] = F.pad(tail, (layer.conv_kernel_size - tail.size(-1), 0)).contiguous()

    def recurrence(self, layer, query, key, value, g, beta):
        # Reuse the projected, convolved inputs. The end-of-action recurrence cannot be truncated.
        _, state = layer.chunk_gated_delta_rule(
            *(x[:, :self.end].contiguous() for x in (query, key, value)), g=g[:, :self.end].contiguous(),
            beta=beta[:, :self.end].contiguous(), initial_state=None,
            output_final_state=True, use_qk_l2norm_in_kernel=True)
        self.cache.recurrent_states[layer.layer_idx] = state

    def finish(self, output, mask, deltas):
        for i in self.cache.transformer_layers:
            self.cache.key_cache[i] = output.past_key_values.key_cache[i][:, :, :self.end].clone()
            self.cache.value_cache[i] = output.past_key_values.value_cache[i][:, :, :self.end].clone()
        hidden = output.last_hidden_state[:, self.end - 1].clone()
        return hidden, self.cache, mask[:, :self.end], deltas


def fork_prefix(prefix):
    hidden, cache, mask, delta = prefix
    fork = copy.copy(cache)
    for name in ('key_cache', 'value_cache', 'conv_states', 'recurrent_states'):
        setattr(fork, name, [x.clone() if x is not None else None for x in getattr(cache, name)])
    return hidden, fork, mask, delta


class ReferenceDecode(EagerDecode):
    """Original kernel/mask path used for warmup parity and unsupported devices."""
    def __init__(self, model, prefix):
        super().__init__(model, prefix)
        self.mask = prefix[2]

    def run(self, count):
        tokens = []
        for _ in range(count):
            raw = self.model._greedy_subtask_tokens(self.hidden)
            valid = (raw >= 0) & (raw < self.model.vocab_size)
            token = torch.where(valid, raw, -1)
            self.hidden, self.cache, self.mask = self.model._decode_generation_step(
                token_ids=token.clamp_min(0), past_key_values=self.cache, attention_mask=self.mask,
                rope_deltas=self.delta)
            tokens.append(token)
        return torch.cat(tokens)


def calibration_tokens(decoder, model):
    budget = model.config.max_subtask_tokens + 1
    result = []
    for offset in range(0, budget, BATCH_TOKENS):
        for token in decoder.run(min(BATCH_TOKENS, budget - offset)).tolist():
            result.append(token)
            if token == model.special_tokens.subtask_end:
                return result
    return result


class DecodeRuntime:
    """Shared by one model's serial GPU worker. A leased graph is private until the generator closes."""
    def __init__(self):
        self.idle = []
        self.capacity = 0
        self.eager_valid = True
        self.graph_error = ''

    def acquire(self, model, prefix, budget):
        if self.capacity and prefix[2].shape[1] + budget <= self.capacity:
            try:
                graph = self.idle.pop() if self.idle else DecodeGraph(model, prefix, self.capacity)
                graph.load(prefix)
                return graph, ''
            except Exception as exc:
                reason = f'decode graph: {exc}'
        elif self.capacity:
            reason = 'decode prefix exceeds graph capacity'
        else:
            reason = self.graph_error
        decoder = EagerDecode if self.eager_valid else ReferenceDecode
        return decoder(model, prefix), reason
