# pi05_lift2 许可

本策略中由 robot-control-compose 项目贡献者原创的源码、测试、说明和配置模板，按 **CC BY-NC-SA 4.0** 授权。分享时请注明项目及策略名、保留已有署名和许可链接；改编时注明改动，以相同许可分享，使用限于非商业目的。[许可全文](https://creativecommons.org/licenses/by-nc-sa/4.0/legalcode)

## 有公开来源的文件

下表以完整文件的 SHA-256 比对本副本和固定提交；每行链接均指向内容相同的公开文件。Sage-PhysicalAI 的 SageVLA-A-series 公开发行采用 CC BY-NC-SA 4.0，项目署名为 Shanghai AI Laboratory。标有 Apache-2.0 的文件另有原作者的明确许可，分发时保留文件内版权和许可声明。模型权重、缓存、第三方依赖另行授权。

| bundle 内文件 | 相同的公开文件 | 许可依据 | SHA-256 |
|---|---|---|---|
| [dependencies/transformers_patch/models/gemma/configuration_gemma.py](dependencies/transformers_patch/models/gemma/configuration_gemma.py) | [InternVLA-A1 · configuration_gemma.py](https://github.com/Sage-PhysicalAI/SageVLA-A-series/blob/6c22d0d10232c3f60d05ede092a0c4400f1b64a1/src/lerobot/policies/pi05/transformers_replace/models/gemma/configuration_gemma.py) | Apache-2.0 文件头 | `26fd0d0f52730ab32b6f337eb73ae9a26cb71ae0915bc49eced1d0e2ed8d0ec6` |
| [dependencies/transformers_patch/models/gemma/modeling_gemma.py](dependencies/transformers_patch/models/gemma/modeling_gemma.py) | [InternVLA-A1 · modeling_gemma.py](https://github.com/Sage-PhysicalAI/SageVLA-A-series/blob/6c22d0d10232c3f60d05ede092a0c4400f1b64a1/src/lerobot/policies/pi05/transformers_replace/models/gemma/modeling_gemma.py) | Apache-2.0 文件头 | `243b189e0524c534abd9efeaf7b69bb2c2487cbb9afa9584e7a93b07a849adb4` |
| [dependencies/transformers_patch/models/paligemma/modeling_paligemma.py](dependencies/transformers_patch/models/paligemma/modeling_paligemma.py) | [InternVLA-A1 · modeling_paligemma.py](https://github.com/Sage-PhysicalAI/SageVLA-A-series/blob/6c22d0d10232c3f60d05ede092a0c4400f1b64a1/src/lerobot/policies/pi05/transformers_replace/models/paligemma/modeling_paligemma.py) | Apache-2.0 文件头 | `c67d4e8c4c12cf18acf7cc97888f6b18f34a57c17f97ee2caa5c261316a1d4ba` |
| [dependencies/transformers_patch/models/siglip/check.py](dependencies/transformers_patch/models/siglip/check.py) | [InternVLA-A1 · check.py](https://github.com/Sage-PhysicalAI/SageVLA-A-series/blob/6c22d0d10232c3f60d05ede092a0c4400f1b64a1/src/lerobot/policies/pi05/transformers_replace/models/siglip/check.py) | CC BY-NC-SA 4.0 上游声明 | `8668ce45b26907e7368123073f590040ed6dfe9b144312a7e017fc544da5f21f` |
| [dependencies/transformers_patch/models/siglip/modeling_siglip.py](dependencies/transformers_patch/models/siglip/modeling_siglip.py) | [InternVLA-A1 · modeling_siglip.py](https://github.com/Sage-PhysicalAI/SageVLA-A-series/blob/6c22d0d10232c3f60d05ede092a0c4400f1b64a1/src/lerobot/policies/pi05/transformers_replace/models/siglip/modeling_siglip.py) | Apache-2.0 文件头 | `ef2e99500f263fdd78db9d4d9a255e29d844eb92f53c25ad640f8056700ef84b` |

InternVLA-A1 分支的声明见 [README](https://github.com/Sage-PhysicalAI/SageVLA-A-series/blob/6c22d0d10232c3f60d05ede092a0c4400f1b64a1/README.md#license-and-citation) 和 [包元数据](https://github.com/Sage-PhysicalAI/SageVLA-A-series/blob/6c22d0d10232c3f60d05ede092a0c4400f1b64a1/pyproject.toml)。其中 siglip/check.py 的依据是该分支的仓库级声明。其余四个补丁保留 Apache 文件头。[Apache-2.0 全文](dependencies/LICENSE-APACHE-2.0)

## 推理模型

`src/rc_pi05_lift2/modeling.py` 的模型算子取自 Sage-PhysicalAI 公开的 InternVLA-A1 提交 `6c22d0d10232c3f60d05ede092a0c4400f1b64a1`。上游文件署名 Physical Intelligence 和 The HuggingFace Inc. team，声明 Apache-2.0；源码保留该文件头。公开版本使用于 LIFT2 推理时的修改包括从完整 checkpoint 离线构造模型、只执行分离的前缀和动作专家前向，以及独立实现的可选动作有效位掩码。项目原创适配的许可见本页首段。[公开模型源码](https://github.com/Sage-PhysicalAI/SageVLA-A-series/blob/6c22d0d10232c3f60d05ede092a0c4400f1b64a1/src/lerobot/policies/pi05/modeling_pi05.py) · [修改与校验记录](THIRD_PARTY.md)
