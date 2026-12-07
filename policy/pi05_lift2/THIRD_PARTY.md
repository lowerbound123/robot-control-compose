# Pi05 LIFT2 推理运行时来源

## 模型算子

公开来源为 Sage-PhysicalAI/SageVLA-A-series 的 InternVLA-A1 分支，固定提交 `6c22d0d10232c3f60d05ede092a0c4400f1b64a1`。原文件 `src/lerobot/policies/pi05/modeling_pi05.py` 的 SHA-256 为 `c617a5fa6ed000925a4d0f6add88a4864dc0a476a537b238af8d8363b2b9127d`。文件头保留 Physical Intelligence 和 The HuggingFace Inc. team 的 Apache-2.0 声明，源自 OpenPI 与 big_vision 的算子保留原注释。[上游文件](https://github.com/Sage-PhysicalAI/SageVLA-A-series/blob/6c22d0d10232c3f60d05ede092a0c4400f1b64a1/src/lerobot/policies/pi05/modeling_pi05.py) · [Apache-2.0 全文](dependencies/LICENSE-APACHE-2.0)

| 推理环节 | 本策略采用的实现 |
|---|---|
| 位置编码、Gemma 配置、注意力掩码、精度选择 | 取自固定公开版本。图像使用视觉投影输出，语言 embedding 乘以隐藏宽度的平方根。 |
| 前缀、KV cache、Euler 去噪 | 沿用公开的 `embed_prefix`、`sample_actions` 和 `denoise_step`。在独立前缀与动作专家前向中裁去训练路径。 |
| 初始化和完整 checkpoint | 裁去公开实现的在线基础模型加载与训练配置。直接从架构构造模型，项目加载器复核所有参数键与形状，并处理权重绑定。 |
| 动作后缀 | 按公开算子的动作投影、时间编码和两层 SiLU 的数学关系实现推理。项目扩展允许传入与动作批次和时间步完全一致的有效位张量，将其转为独立的布尔掩码。省略时所有动作有效，后缀第一步开启动作注意力块。 |
| 模型外的输入和输出 | 项目的 `backend.py` 处理 RGB resize/pad、mean/std、状态 token 和 14 维动作还原。策略目录内负责夹爪处理和 SDK 缓存/融合。 |

## Transformers 4.57.1 补丁

运行镜像内的完整策略目录包含 `LICENSE.md`、`THIRD_PARTY.md`、`dependencies/LICENSE-APACHE-2.0` 和五个补丁。Dockerfile 使用 `policy-deps` 构建上下文校验并安装补丁，然后复制经 `.dockerignore` 筛选的策略目录。单独构建的 Python wheel/sdist 包含业务模块和上述三份许可资料，Transformers 补丁由镜像安装阶段交付。

五个文件与同一公开提交的 `src/lerobot/policies/pi05/transformers_replace/models/` 逐字节相同。构建时和加载时均校验内容摘要。各文件的署名和许可见[逐文件清单](LICENSE.md)。[上游补丁目录](https://github.com/Sage-PhysicalAI/SageVLA-A-series/tree/6c22d0d10232c3f60d05ede092a0c4400f1b64a1/src/lerobot/policies/pi05/transformers_replace/models)

| Transformers 补丁 | SHA256 |
|---|---|
| `models/gemma/configuration_gemma.py` | `26fd0d0f52730ab32b6f337eb73ae9a26cb71ae0915bc49eced1d0e2ed8d0ec6` |
| `models/gemma/modeling_gemma.py` | `243b189e0524c534abd9efeaf7b69bb2c2487cbb9afa9584e7a93b07a849adb4` |
| `models/paligemma/modeling_paligemma.py` | `c67d4e8c4c12cf18acf7cc97888f6b18f34a57c17f97ee2caa5c261316a1d4ba` |
| `models/siglip/check.py` | `8668ce45b26907e7368123073f590040ed6dfe9b144312a7e017fc544da5f21f` |
| `models/siglip/modeling_siglip.py` | `ef2e99500f263fdd78db9d4d9a255e29d844eb92f53c25ad640f8056700ef84b` |

`tests/fixtures/pi05_lift2/` 的配置仅保留推理相关字段；权重形状来自实际 pi05_zero 的 safetensors header，不包含训练权重。`reference_output.json` 是在已知 dev 环境中，以缩小架构、确定性合成参数、固定输入和噪声运行得到的参考输出；仅替换基础大模型加载，不修改参考前向算子。它用于防止后续升级悄悄改变模型数学，不能替代完整模型真机验收。
