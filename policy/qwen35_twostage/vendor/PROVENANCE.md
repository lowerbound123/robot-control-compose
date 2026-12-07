# Qwen3.5 action inference sources

The deployed model subset comes from Shanghai AI Laboratory's public SageVLA-A-series release. Each record in `SOURCE_MANIFEST.json` names the original Git path, commit, source SHA-256, installed path and resulting SHA-256. The release license is CC BY-NC-SA 4.0. Original Apache-2.0 file notices and the Apache license text accompany the derived modules. No model weights are included.

- The A1.5 model, optimized action expert, action token definitions, chat transform, LeRobot checkpoint reader, preprocessing and utility modules come from commit `3a6b7a46aa479dd0b6a3af6a59ada366b3e34dd8`. The inference subset removes training dataset and video-generation dependencies.
- The legacy ACOne schema and Transformers baseline use public commit `e6fc904f9edbfb14532e97095fc2372202517f76`. The three device-local PyTorch buffer allocations preserve graph capture behavior.
- The model retains the checkpoint registry ID, action expert parameter names, learned token projections, 50-frame output and legacy defaults. The two RC workflows use their own CPU/GPU adapter at `src/rc_qwen35_twostage/backend.py`. The two-stage adapter renews its subtask on the configured cadence, strips FAST tokens and clears the cache on reset.
- Model precision, CUDA graph compatibility, checkpoints and sensor data are properties of the deployment. Offline fixture results are recorded separately from target-GPU validation.

[Public A1.5 model](https://github.com/Sage-PhysicalAI/SageVLA-A-series/tree/3a6b7a46aa479dd0b6a3af6a59ada366b3e34dd8/src/lerobot/policies/internvla_a1_5) · [Public patch baseline](https://github.com/Sage-PhysicalAI/SageVLA-A-series/blob/e6fc904f9edbfb14532e97095fc2372202517f76/src/lerobot/policies/internvla_a1_5/transformers_replace/models/qwen3_5/modeling_qwen3_5.py)
