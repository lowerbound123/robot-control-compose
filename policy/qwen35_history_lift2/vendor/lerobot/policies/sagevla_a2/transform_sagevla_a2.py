#!/usr/bin/env python

# Copyright 2025 Physical Intelligence and The HuggingFace Inc. team. All rights reserved.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Data transforms of SageVLA-A2: FAST tokenization, future-frame extraction and the prompt processor.

Prompt layout of one user message::

    <|ctx_hist|> <video: head-camera history clip>
    [Task: ...; ]Control Mode: <joint|eef>; Predict Mode: <|action_image|>; Output: <Subtask, Action, ...>
    <|ctx_now|> <current camera images>
    State: <|learned_state|>
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import cache
from pathlib import Path
from typing import Any

import numpy as np
import torch
import torch.nn.functional as F  # noqa: N812
from filelock import FileLock
from transformers import AutoProcessor
from transformers.dynamic_module_utils import HF_MODULES_CACHE
from transformers.models.qwen3_5 import Qwen3_5Tokenizer
from transformers.models.qwen3_vl import Qwen3VLProcessor
from transformers.video_utils import VideoMetadata

from lerobot.dataset_schemas import get_schema
from lerobot.policies.sagevla_a2.ibq_codec import IBQ_DOWNSAMPLE_FACTOR
from lerobot.policies.sagevla_a2.tokenization_sagevla_a2 import (
    ACTION_IMAGE_TOKEN,
    ACTION_TOKEN_MIN,
    CTX_HIST_TOKEN,
    CTX_HIST_TOKEN_ID,
    CTX_MARKERS,
    CTX_NOW_TOKEN,
    CTX_NOW_TOKEN_ID,
    CTX_TOKEN_START,
    DEFAULT_FAST_TOKENIZER_NAME,
    FUTURE_VIEW_SAMPLING_ALL,
    IBQ_KIND_COND,
    IBQ_KIND_FUTURE,
    IMAGE_ACTION_TOKEN,
    LANGUAGE_FIELDS,
    LEARNED_STATE_TOKEN,
    ORDER_FUTURE_FIRST,
    PINNED_FIRST_FRAME_COPIES,
    ContextSlot,
    UnifiedSequenceBuilder,
    ensure_unified_special_tokens,
    fast_ids_to_qwen_ids,
    order_from_name,
    resolve_local_snapshot,
    sample_future_views,
    sample_order,
)
from lerobot.transforms.constants import SYSTEM_MESSAGE
from lerobot.transforms.core import DataDict, DataTransformFn
from lerobot.transforms.utils import pad_to_multiple, resize_with_pad
from lerobot.utils.constants import ACTION, OBS_IMAGES, OBS_STATE, OBS_STR

FAST_TOKEN_KEY = "action.fast_tokens"
FUTURE_GRID_HW_KEY = "observation.future_frame.grid_hw"
FUTURE_VIEW_INDICES_KEY = "unified.future_view_indices"
IBQ_KIND_KEY = "unified.ibq_kind"
IBQ_COORDS_KEY = "unified.ibq_coords"
PIXEL_VALUES_VIDEOS_KEY = f"{OBS_STR}.pixel_values_videos"
VIDEO_GRID_THW_KEY = f"{OBS_STR}.video_grid_thw"
# The IBQ frames a sample carries for online tokenization, packed the way Qwen packs ``pixel_values`` so
# frames of any size collate by concatenation: every frame's pixels as ``[sum(H*W), 3]`` rows in raster
# order, one ``(kind, camera, H, W)`` row per frame and the frame count per sample.
IBQ_FRAMES_KEY = "unified.ibq_frames"
IBQ_FRAME_META_KEY = "unified.ibq_frame_meta"
IBQ_FRAME_COUNT_KEY = "unified.ibq_frame_count"
# Context sampler -> processor: the history clip of this sample.
CONTEXT_SLOTS_KEY = "context.slots"
# build_inference -> model: the forced language segment body (zero-padded to max_subtask_tokens), its
# length, and whether the model decodes the remaining fields.
LANGUAGE_IDS_KEY = "observation.language_ids"
LANGUAGE_LENGTH_KEY = "observation.language_length"
LANGUAGE_GENERATE_KEY = "observation.language_generate"


def future_image_key(index: int) -> str:
    return f"observation.future_frame.image{index}"


def pack_ibq_frames(frames: Sequence[tuple[int, int, torch.Tensor]]) -> DataDict:
    """Pack ``(kind, camera, [3,H,W] frame)`` triples; ``kind`` is the body kind the frame fills."""
    pixels = [torch.as_tensor(frame).permute(1, 2, 0).reshape(-1, 3).to(torch.float32) for _, _, frame in frames]
    meta = [(int(kind), int(camera), int(frame.shape[1]), int(frame.shape[2])) for kind, camera, frame in frames]
    return {
        IBQ_FRAMES_KEY: torch.cat(pixels) if pixels else torch.zeros((0, 3), dtype=torch.float32),
        IBQ_FRAME_META_KEY: torch.tensor(meta, dtype=torch.long).reshape(-1, 4),
        IBQ_FRAME_COUNT_KEY: torch.tensor(len(meta), dtype=torch.long),
    }


def unpack_ibq_frames(batch: Mapping[str, Any]) -> list[dict[tuple[int, int], torch.Tensor]]:
    """Per batch row, ``{(kind, camera): [3,H,W]}``; a single sample (scalar count) is one row."""
    pixels = torch.as_tensor(batch[IBQ_FRAMES_KEY]).reshape(-1, 3)
    meta = torch.as_tensor(batch[IBQ_FRAME_META_KEY]).reshape(-1, 4).tolist()
    counts = torch.as_tensor(batch[IBQ_FRAME_COUNT_KEY]).reshape(-1).tolist()
    if sum(counts) != len(meta) or sum(height * width for _, _, height, width in meta) != pixels.shape[0]:
        raise ValueError("Packed IBQ frames, frame meta and frame counts disagree")
    rows, offset, frame_index = [], 0, 0
    for count in counts:
        row = {}
        for kind, camera, height, width in meta[frame_index : frame_index + count]:
            row[(kind, camera)] = pixels[offset : offset + height * width].reshape(height, width, 3).permute(2, 0, 1)
            offset += height * width
        frame_index += count
        rows.append(row)
    return rows


def _images_grid_hw(images: Sequence[torch.Tensor]) -> torch.Tensor:
    """IBQ token grid ``[V,2]`` (H/16, W/16) of the given CHW images."""
    return torch.tensor(
        [(image.shape[-2] // IBQ_DOWNSAMPLE_FACTOR, image.shape[-1] // IBQ_DOWNSAMPLE_FACTOR) for image in images],
        dtype=torch.long,
    )


def _single_chw_image(value: Any) -> torch.Tensor:
    image = torch.as_tensor(value)
    return image[0] if image.ndim == 4 else image


def _bernoulli(probability: float) -> bool:
    """p==0/p==1 skip the RNG entirely, like ``sample_order``."""
    if probability <= 0.0:
        return False
    return probability >= 1.0 or float(torch.rand(()).item()) < probability


def _one_line(text: Any) -> str:
    """Field text on one line: the language segment uses newlines as field delimiters."""
    return " ".join(str(text).split())


@cache
def _load_processor(snapshot: str) -> tuple[Qwen3VLProcessor, Qwen3_5Tokenizer, Any]:
    """Once per process: each repo hydrates its own transform copy, and a rank can hold hundreds of repos."""
    processor = Qwen3VLProcessor.from_pretrained(snapshot, local_files_only=True)
    tokenizer = Qwen3_5Tokenizer.from_pretrained(snapshot, local_files_only=True)
    processor.tokenizer = tokenizer
    return processor, tokenizer, ensure_unified_special_tokens(tokenizer)


@DataTransformFn.register_subclass("sagevla_a2_processor")
@dataclass
class SageVLAA2ProcessorTransformFn(DataTransformFn):
    """Compose the Qwen prompt and the unified token sequence into model inputs.

    ``__call__`` is the training path (targets included); ``build_inference`` is the deployment path
    (prefix only).  Both render the same prompt for the same frame.
    """

    vlm_model_name_or_path: str = "Qwen/Qwen3.5-4B"
    max_prompt_tokens: int = 1300
    max_subtask_tokens: int = 128
    max_action_tokens: int = 300
    max_state_dim: int = 32
    future_first_probability: float = 0.5
    inference_order: str = "action_first"
    generate_subtask: bool = True
    future_image_indices: tuple[int, ...] = (0, 1, 2)
    # The candidates this dataset really has (hydrate); () means all of them.
    available_view_indices: tuple[int, ...] = ()
    max_future_grid_hw: tuple[int, int] = (16, 16)
    # "long_side": the cond/future frames are the resized frames zero-padded on the bottom/right up to
    # multiples of 16; "pad": they are padded to ibq_image_resolution.
    ibq_image_resize_mode: str = "long_side"
    ibq_image_resolution: tuple[int, int] = (256, 256)
    max_num_views: int = 3
    max_predicted_views: int = 2
    future_view_sampling: str = FUTURE_VIEW_SAMPLING_ALL
    predict_future_images: bool = True
    context_slot_count: int = 32
    pin_first_frame: bool = False
    context_fps: float = 30.0
    # Per-field draw probabilities of the language segment; a field is rendered only when drawn and
    # annotated (LoadActionTextFromJsonlTransformFn outputs).  generate_subtask gates them all.
    memory_probability: float = 1.0
    scene_probability: float = 1.0
    subtask_probability: float = 0.8
    task_key: str = "task"
    memory_key: str = "previous_sub_task"
    scene_key: str = "scene_caption"
    subtask_key: str = "sub_task"
    action_mode: str = "joint"
    _processor: Any | None = field(default=None, init=False, repr=False, compare=False)
    _tokenizer: Any | None = field(default=None, init=False, repr=False, compare=False)
    _builder: UnifiedSequenceBuilder | None = field(default=None, init=False, repr=False, compare=False)


    def __call__(self, data):
        raise NotImplementedError("use build_inference for a deployed policy")

    def _ensure_loaded(self) -> None:
        if self._processor is not None:
            return
        snapshot = resolve_local_snapshot(self.vlm_model_name_or_path)
        self._processor, self._tokenizer, special_ids = _load_processor(str(snapshot))
        self._builder = UnifiedSequenceBuilder(
            special_tokens=special_ids,
            max_prompt_tokens=self.max_prompt_tokens,
            max_subtask_tokens=self.max_subtask_tokens,
            max_action_tokens=self.max_action_tokens,
            max_future_grid_hw=self.max_future_grid_hw,
            max_num_views=self.max_num_views,
            max_predicted_views=self.max_predicted_views,
            predict_future_images=self.predict_future_images,
        )

    # ---- prompt ----------------------------------------------------------------------------

    def _meta_text(self, data: DataDict, *, requested_order: int, language_fields: Sequence[str]) -> str:
        """Task (omitted when empty), control mode, predict mode and the Output list; language fields first."""
        task = str(data.get(self.task_key, "")).strip()
        if any(marker in task for marker in CTX_MARKERS):
            raise ValueError("Task text contains a reserved context marker")
        future_output = "Future Image" if len(self.future_image_indices) == 1 else "Future Images"
        if requested_order == ORDER_FUTURE_FIRST:
            predict_mode, outputs = IMAGE_ACTION_TOKEN, [future_output, "Action"]
        else:
            predict_mode, outputs = ACTION_IMAGE_TOKEN, ["Action", future_output]
        if not self.predict_future_images:
            outputs.remove(future_output)
        task_fragment = f"Task: {task}; " if task else ""
        return (
            f"{task_fragment}Control Mode: <{self.action_mode}>; "
            f"Predict Mode: {predict_mode}; Output: <{', '.join([*language_fields, *outputs])}>\n"
        )

    def _history(self, data: DataDict) -> list[ContextSlot]:
        """The sample's history clip, capped to its newest ``context_slot_count`` frames (+ the pinned first)."""
        slots = list(data.get(CONTEXT_SLOTS_KEY, ()))
        cap = self.context_slot_count + PINNED_FIRST_FRAME_COPIES * self.pin_first_frame
        return slots[-cap:]

    def _current_images(self, data):
        return [_single_chw_image(data[key]) for index in range(self.max_num_views)
                if (key := f"{OBS_IMAGES}.image{index}") in data and bool(data.get(key + "_mask", False))]

    def _clip_content(self, slots):
        if not slots:
            return [], [], [], []
        if getattr(self, "batch_uint8_history", False):
            video = torch.from_numpy(np.ascontiguousarray(np.stack([slot.image for slot in slots]))).float().div_(255.)
        else:
            video = torch.stack([_single_chw_image(slot.image) for slot in slots])
        metadata = VideoMetadata(total_num_frames=len(slots), fps=float(self.context_fps),
                                 frames_indices=[slot.frame_index for slot in slots])
        content = [{"type": "text", "text": CTX_HIST_TOKEN + " "}, {"type": "video"}, {"type": "text", "text": "\n"}]
        return content, [video], [metadata], [(CTX_HIST_TOKEN, CTX_HIST_TOKEN_ID)]

    def _process_prompt(
        self, data: DataDict, *, requested_order: int, language_fields: Sequence[str]
    ) -> tuple[Any, torch.Tensor]:
        """Render and process the prompt; returns the processor output and the prefix ids with markers."""
        history = self._history(data)
        content: list[dict[str, Any]] = []
        video_kwargs: dict[str, Any] = {}
        markers = []
        content, clips, metadata, markers = self._clip_content(history)
        if clips:
            video_kwargs.update(videos=clips, video_metadata=metadata, do_sample_frames=False)
        header = {"type": "text", "text": self._meta_text(data, requested_order=requested_order, language_fields=language_fields)}
        if getattr(self, "context_meta_position", "last") == "first":
            content.insert(0, header)
        else:
            content.append(header)

        images = self._current_images(data)
        if not images:
            raise ValueError("SageVLA-A2 requires at least one valid current camera")
        # Mark the current observation, so "what follows is now" is a token rather than a block position.
        content.append({"type": "text", "text": f"{CTX_NOW_TOKEN} "})
        markers.append((CTX_NOW_TOKEN, CTX_NOW_TOKEN_ID))
        content.extend({"type": "image"} for _ in images)
        content.append({"type": "text", "text": f"\nState: {LEARNED_STATE_TOKEN}"})

        messages = [{"role": "system", "content": SYSTEM_MESSAGE}, {"role": "user", "content": content}]
        prompt = self._processor.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
        processed = self._processor(
            text=[prompt], images=images, do_rescale=False, return_tensors="pt", padding=False, truncation=False,
            **video_kwargs,
        )
        return processed, self._replace_marker_spans(processed.input_ids[0], markers)

    def _replace_marker_spans(self, input_ids: torch.Tensor, markers: Sequence[tuple[str, int]]) -> torch.Tensor:
        """Replace each rendered marker text span (in render order) with its sparse model-global id."""
        ids = input_ids.tolist()
        if any(token_id >= CTX_TOKEN_START for token_id in ids):
            raise ValueError("input_ids already contain context marker ids")
        output, cursor = [], 0
        for text, token_id in markers:
            needle = self._tokenizer(text, add_special_tokens=False).input_ids
            start = next(
                (index for index in range(cursor, len(ids) - len(needle) + 1) if ids[index : index + len(needle)] == needle),
                None,
            )
            if start is None:
                raise ValueError(f"Rendered prompt is missing marker {text}")
            output.extend([*ids[cursor:start], token_id])
            cursor = start + len(needle)
        output.extend(ids[cursor:])
        return torch.tensor(output, dtype=torch.long)

    # ---- language segment ------------------------------------------------------------------

    def _encode_language(self, fields: Mapping[str, str], *, open_field: str | None = None) -> torch.Tensor:
        """Segment body ids: ``Name: text`` per field, newline-joined.

        Every piece (label, text, newline) is tokenized alone, so BPE never merges across a field boundary
        and a prefix forced at inference is id-identical to the training body.  ``open_field`` appends the
        newline and the label of the first field the model is left to decode.
        """
        pieces: list[str] = []
        names = list(fields)
        for position, name in enumerate(names):
            pieces.extend((f"{name}:", f" {fields[name]}"))
            if position + 1 < len(names) or open_field is not None:
                pieces.append("\n")
        if open_field is not None:
            pieces.append(f"{open_field}:")
        ids = [token for piece in pieces for token in self._tokenizer(piece, add_special_tokens=False).input_ids]
        return torch.tensor(ids, dtype=torch.long)

    def _sample_language(self, data: DataDict) -> dict[str, str]:
        """Each annotated field is drawn independently; none drawn gives the action-only header."""
        if not self.generate_subtask:
            return {}
        keys = {"Memory": self.memory_key, "Scene": self.scene_key, "Subtask": self.subtask_key}
        probabilities = {
            "Memory": self.memory_probability, "Scene": self.scene_probability, "Subtask": self.subtask_probability
        }
        fields = {}
        for name in LANGUAGE_FIELDS:
            text = _one_line(data.get(keys[name], ""))
            if text and _bernoulli(probabilities[name]):
                fields[name] = text
        return fields

    # ---- IBQ frames ------------------------------------------------------------------------

    def _ibq_frame(self, image: torch.Tensor) -> torch.Tensor:
        """The IBQ codec's view of a resized frame, still in [0,1]; see ``ibq_image_resize_mode``."""
        if self.ibq_image_resize_mode == "long_side":
            return pad_to_multiple(torch.as_tensor(image), IBQ_DOWNSAMPLE_FACTOR)
        return resize_with_pad(torch.as_tensor(image), *self.ibq_image_resolution)

    def _cond_frames(self, data: DataDict, view_indices: Sequence[int]) -> list[tuple[int, int, torch.Tensor]]:
        """Conditioning frames: the current frames under the IBQ geometry (same grid as the future frame)."""
        return [(IBQ_KIND_COND, index, self._ibq_frame(data[f"{OBS_IMAGES}.image{index}"])) for index in view_indices]

    def _model_inputs(self, *, state: torch.Tensor, processed: Any, sequence: dict[str, torch.Tensor]) -> DataDict:
        """Model-input fields shared by the training and inference outputs; video fields always exported
        so the collate key set is batch-stable."""
        pixel_values = processed.pixel_values
        pixel_values_videos = processed.get("pixel_values_videos")
        video_grid_thw = processed.get("video_grid_thw")
        if pixel_values_videos is None:
            pixel_values_videos = pixel_values.new_zeros((0, pixel_values.shape[-1]))
            video_grid_thw = torch.zeros((0, 3), dtype=torch.long)
        return {
            OBS_STATE: state,
            f"{OBS_STR}.pixel_values": pixel_values,
            f"{OBS_STR}.image_grid_thw": processed.image_grid_thw,
            PIXEL_VALUES_VIDEOS_KEY: pixel_values_videos,
            VIDEO_GRID_THW_KEY: torch.as_tensor(video_grid_thw).long(),
            f"{OBS_STR}.input_ids": sequence["input_ids"],
            f"{OBS_STR}.attention_mask": sequence["attention_mask"],
            FUTURE_GRID_HW_KEY: sequence["future_grid_hw"],
            FUTURE_VIEW_INDICES_KEY: sequence["future_view_indices"],
            IBQ_KIND_KEY: sequence["ibq_kind"],
            IBQ_COORDS_KEY: sequence["ibq_coords"],
        }

    # ---- training / inference --------------------------------------------------------------


    def build_inference(
        self,
        data: DataDict,
        *,
        history: Sequence[ContextSlot] = (),
        include_task: bool = True,
        inference_order: str | None = None,
        view_indices: tuple[int, ...] | None = None,
        language: Mapping[str, str] | None = None,
        generate: Sequence[str] | None = None,
    ) -> DataDict:
        """Inference prefix for one frame, after the same resize / remap / normalization as training.

        ``language`` holds the fields given by the caller (``{"Memory": ..., "Subtask": ...}``), ``generate``
        the fields the model decodes after them; the prompt announces both.  ``generate=None`` means
        ``("Subtask",)`` when generate_subtask is on and the caller did not give one, else nothing.  Forced
        fields must all precede the generated ones in ``LANGUAGE_FIELDS`` order.
        """
        self._ensure_loaded()
        forced = {name: _one_line(text) for name, text in (language or {}).items()}
        if generate is None:
            generate = ("Subtask",) if self.generate_subtask and "Subtask" not in forced else ()
        if (set(forced) | set(generate)) - set(LANGUAGE_FIELDS) or set(forced) & set(generate):
            raise ValueError(f"language / generate must be disjoint subsets of {LANGUAGE_FIELDS}")
        forced = {name: forced[name] for name in LANGUAGE_FIELDS if name in forced}
        generate = tuple(name for name in LANGUAGE_FIELDS if name in generate)
        if forced and generate and LANGUAGE_FIELDS.index(list(forced)[-1]) > LANGUAGE_FIELDS.index(generate[0]):
            raise ValueError(f"Given fields must precede generated ones in {LANGUAGE_FIELDS} order")

        requested_order = order_from_name(inference_order or self.inference_order)
        if view_indices is None:
            view_indices = (self.available_view_indices or self.future_image_indices)[: self.max_predicted_views]
        data = {**data, CONTEXT_SLOTS_KEY: list(history)}
        if not include_task:
            data[self.task_key] = ""
        processed, prefix_ids = self._process_prompt(
            data, requested_order=requested_order, language_fields=(*forced, *generate)
        )
        cond_frames = self._cond_frames(data, view_indices)
        sequence = self._builder.build_inference_prefix(
            prefix_input_ids=prefix_ids, requested_order=requested_order,
            future_grid_hw=_images_grid_hw([frame for _, _, frame in cond_frames]), view_indices=view_indices,
        )
        state = torch.as_tensor(data[OBS_STATE])
        state = F.pad(state, (0, self.max_state_dim - state.shape[0]))
        output = self._model_inputs(state=state, processed=processed, sequence=sequence)
        output.update(pack_ibq_frames(cond_frames))
        ids = self._encode_language(forced, open_field=generate[0] if generate else None)
        if ids.numel() > self.max_subtask_tokens:
            raise ValueError(f"Given language fields take {ids.numel()} tokens, over max_subtask_tokens")
        output[LANGUAGE_IDS_KEY] = F.pad(ids, (0, self.max_subtask_tokens - ids.numel()))
        output[LANGUAGE_LENGTH_KEY] = torch.tensor(ids.numel(), dtype=torch.long)
        output[LANGUAGE_GENERATE_KEY] = torch.tensor(bool(generate))
        return output


def parse_language_segment(text: str) -> dict[str, str]:
    """Inverse of the segment rendering: ``Name: text`` lines -> ``{name: text}``, unknown lines dropped."""
    fields: dict[str, str] = {}
    for line in text.split("\n"):
        name, separator, value = line.partition(":")
        if separator and name.strip() in LANGUAGE_FIELDS:
            fields[name.strip()] = value.strip()
    return fields
