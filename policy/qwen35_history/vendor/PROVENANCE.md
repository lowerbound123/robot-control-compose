# Qwen3.5 context-video action inference subset

Extracted on 2026-11-06 from the user-designated checkout at
`10.6.3.69:/home/pjlab/caijh/qwen3_5_vqa/lerobot_lab`, commit
`314c3fcbcfeedc95b2899145dba5c34e4292eda4`.
`deploy/acone/infer_a2.py` was untracked there: its SHA-256 is
`90eb883e86a4a2d9840c52fecd90bdd0b8c5674314539c0c80464a9acbced321`.
The runtime never imports that checkout or the existing Qwen policy's vendor tree.

`SOURCE_MANIFEST.json` records source and resulting hashes. Existing repository
inference-only checkpoint loaders, schema and small utilities are independently
snapshotted where recorded as `vendor/qwen35/...`; their earlier origin remains
documented in that directory. They are not runtime dependencies of this copy.

## Adaptations

- Preserve checkpoint dataclass fields, token/marker IDs, prompt construction,
  resize/normalization/reorder numerics, image/video embedding, state projections,
  prefix cache, action expert and Euler inference.
- Exclude training datasets/optimizers, loss computation, FAST decoding
  and IBQ model implementation. Retain IBQ token geometry and
  vocabulary layout because existing checkpoint weights and prompt headers need
  them even on the action-first route. Unsupported execution paths raise errors.
- Extract only the required normalization/resize/reorder transforms. Parse the
  saved dataset statistics and processor parameters without TrainPipelineConfig.
- Snapshot minimal package initializers to avoid registering unrelated policies.
- Import `packaging.version` explicitly in the checkpoint loader, avoiding an
  import-order dependency when validating the safetensors version. Deferred
  device moves retain the source behavior.
- `rc_qwen35_history/graphs.py` extracts the denoise and prefix graph helpers from
  infer_a2.py; robot control, ROS, input(), image dumps and the original scheduler
  are replaced by the project's existing callback/lifecycle boundary.
- Reject nonfinite prefix graph/reference differences, as well as differences
  above the original 0.05 threshold.
- The new Qwen3.5 Transformers patch is mounted read-only and checked against
  Transformers 5.2.0 before model import. Three delta-rule fallback zero buffers
  allocate directly on the input device, preserving dtype and recurrence while
  avoiding host allocation during CUDA graph capture. This does not alter the
  patch used by the two existing Qwen policies.

## Licenses and assets

LICENSE preserves the source repository license (Shanghai AI Laboratory
proprietary terms); original per-file Apache notices and LICENSE-APACHE-2.0 are
retained. This subset grants no additional rights and is not wholly Apache-licensed.
No weights, tokenizer assets, camera frames or training data are included.

Target: independent Python 3.11 Linux container, Torch2.10+CUDA12.8,
torchvision0.25, Transformers5.2.0. Dependencies are pinned and hashed in the
policy directory. The shared history image pins FLA and includes the compiler
needed by Triton at runtime. The runtime also installs the pinned causal-conv1d binary wheel.
Latency and CUDA graph support require target-GPU validation.


This snapshot is owned by `policy/qwen35_history/vendor`. Historical `source` paths in SOURCE_MANIFEST.json record the original snapshot provenance; they are not runtime imports or mounts. Derived implementation paths point to this policy's own `src/rc_qwen35_history`.

## Optional language generation (2026-11-13)

Restored the action-first language segment helpers from the same designated
reference checkout's `src/lerobot/policies/qwen3_5_context_video_ki/modeling_qwen3_5_context_video_ki.py`.
The reference file SHA-256 is `a8ac4c33b59ca77aab6f7a426e2d41430cf324f932851c0771dad9af781639ad`.
Only text-logit projection, greedy segment decoding, one-token cache continuation,
text decoding, and the closed language segment before action prefill are retained.
Future-image and FAST generation remain unsupported in this deployment subset.
Language requests use eager prefix execution; the action denoise graph remains available.
The runtime uses this directory's source only and does not import the reference checkout.

The optional per-observation visual feature input used by a2_optimized reuses
the pooled current-image and history-video tensors in its two action-first
prompts. Both paths retain the same placeholder count checks and embedding layout.

A2 opts into batching its owned uint8 history frames before normalization and
batching independent, equal-length visual slices for SDPA. The shared Qwen
vision patch supports this layout in both eager inference and prefix graph capture.

A2 optionally snapshots convolution and gated-delta states at the language branch inside an ordinary action prefill. Its private one-token decode path supplies the unpadded attention mask and supports indexed static cache writes during CUDA graph replay.
