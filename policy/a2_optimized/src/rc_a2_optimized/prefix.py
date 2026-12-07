"""Prompt geometry and cached visual constants for the public A2 backbone."""
import torch
from lerobot.policies.sagevla_a2.tokenization_sagevla_a2 import CTX_TOKEN_START, CTX_TOKEN_END


def semantic_prompt(model, model_input):
    return model._extract_semantic_prefix(torch.as_tensor(model_input['observation.input_ids']).long(),
                                         torch.as_tensor(model_input['observation.attention_mask']).bool(),
                                         mode_token=model.special_tokens.action_image)


def prompt_layout(model, tokens, image_grid, video_grid):
    ids = torch.tensor(tokens, dtype=torch.long)
    markers = (ids >= CTX_TOKEN_START) & (ids < CTX_TOKEN_END)
    safe = ids.masked_fill(markers, 0)
    if safe.lt(0).any() or safe.ge(model.vocab_size).any():
        raise ValueError("prefix token outside checkpoint vocabulary")
    mask = torch.ones((1, len(tokens)), dtype=torch.bool)
    positions, deltas = model._build_position_ids(safe[None], image_grid, mask, video_grid_thw=video_grid)
    slots = {label: (safe == token).nonzero().flatten() for label, token in (
        ('image', model.qwen.config.image_token_id), ('video', model.qwen.config.video_token_id),
        ('state', model.special_tokens.learned_state))}
    slots['marker'] = markers.nonzero().flatten()
    merge = model.qwen.model.visual.spatial_merge_size ** 2
    for label, grid in (('image', image_grid), ('video', video_grid)):
        count = 0 if grid is None else int(grid.prod(-1).sum()) // merge
        if len(slots[label]) != count:
            raise ValueError(f"{label} placeholder count differs from its grid")
    if len(slots['state']) != 1:
        raise ValueError("expected one state placeholder")
    return dict(ids=safe, positions=positions, deltas=deltas, mask=mask, slots=slots,
                marker_index=ids[markers] - CTX_TOKEN_START)


def vision_constants(visual, grid):
    positions = visual.fast_pos_embed_interpolate(grid)
    rotation = visual.rot_pos_emb(grid).reshape(len(positions), -1)
    frequencies = rotation.repeat(1, 2)
    lengths = torch.repeat_interleave(grid[:, 1:].prod(1), grid[:, 0])
    offsets = torch.nn.functional.pad(lengths.cumsum(0, dtype=torch.int32), (1, 0))
    return dict(pos_embeds=positions, position_embeddings=(frequencies.cos(), frequencies.sin()),
                cu_seqlens=offsets, sdpa_slice_lengths=visual.sdpa_slice_lengths(offsets))


def encode_vision(visual, pixels, constants):
    hidden = visual.patch_embed(pixels.to(dtype=visual.dtype)) + constants['pos_embeds']
    for block in visual.blocks:
        hidden = block(hidden, position_embeddings=constants['position_embeddings'],
                       cu_seqlens=constants['cu_seqlens'], sdpa_slice_lengths=constants['sdpa_slice_lengths'])
    return visual.merger(hidden)
