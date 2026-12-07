# Public source inventory

The inference code uses Shanghai AI Laboratory’s SageVLA-A2 source from the fixed revision below. The inventory gives the original Git path, SHA-256 of upstream bytes and SHA-256 of the shipped file. RC adapters expose the legacy checkpoint module names, serialized fields and callbacks. Empty package initializers have no upstream dependency.

| Component | Deployment changes |
|---|---|
| LeRobot configuration, policy loading, transforms and robot schemas | Select the public modules used by inference. Both robot mappings use the published joint and camera order. |
| SageVLA-A2 model, processor and vocabulary | Support the legacy qwen3_5_context_video_ki type. Preserve prompt metadata position, current cameras, sample timestamps, optional language generation, float32 action projections and tied weights. |
| Flow sampling and prefix graphs | Extract the published static KV buffers, Euler loop and graph capture. Reject nonfinite calibration differences. |
| Transformers patch | Use the published Qwen 3.5 patch for Transformers 5.2.0 with applicable project changes below. |

[SageVLA-A2 model](https://github.com/Sage-PhysicalAI/SageVLA-A-series/blob/3a6b7a46aa479dd0b6a3af6a59ada366b3e34dd8/src/lerobot/policies/sagevla_a2/modeling_sagevla_a2.py) · [Public graph source](https://github.com/Sage-PhysicalAI/SageVLA-A-series/blob/3a6b7a46aa479dd0b6a3af6a59ada366b3e34dd8/deploy/infer_sagevla_a2.py) · [Upstream license](https://github.com/Sage-PhysicalAI/SageVLA-A-series/blob/3a6b7a46aa479dd0b6a3af6a59ada366b3e34dd8/LICENSE) · [Inventory](SOURCE_MANIFEST.json)

Project commit 1e6cde3 introduced device-local zero allocation. Commits 02e2e71 and 4678f42 provide visual SDPA batching and language cache extensions. This source owns its asynchronous language refresh, decoder graphs and single-checkpoint materialization. Files with Apache-2.0 headers retain their notices. Weights, tokenizers, caches and credentials are separate deployment inputs. [Apache-2.0](LICENSE-APACHE-2.0)
