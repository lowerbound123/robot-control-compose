# qwen35_twostage 许可

robot-control-compose 项目贡献者对本策略的原创适配器、配置和测试采用 CC BY-NC-SA 4.0。请保留作者署名及许可链接，注明改动，在非商业条件下以相同许可分享改编内容。[许可全文](https://creativecommons.org/licenses/by-nc-sa/4.0/legalcode)

## 模型实现

本 bundle 的模型实现以 Shanghai AI Laboratory 的 SageVLA-A-series 公开 InternVLA-A1.5 为来源。推理子集沿用公开模型的参数树和动作去噪器，注册原有 `qwen3_5vla_ki_wan` checkpoint 类型，保留旧配置默认值、ACOne 动作映射和提示词格式。变更与逐文件原始及本地 SHA-256 记录在来源清单中。[上游许可](vendor/LICENSE) · [上游源码](https://github.com/Sage-PhysicalAI/SageVLA-A-series/tree/3a6b7a46aa479dd0b6a3af6a59ada366b3e34dd8/src/lerobot/policies/internvla_a1_5) · [来源清单](vendor/SOURCE_MANIFEST.json)

LeRobot、Qwen 和 Transformers 文件保留其原有 Physical Intelligence、Hugging Face 和 Qwen Team 署名及 Apache-2.0 文件头。包中保留完整 Apache 文本。checkpoint、基础模型、tokenizer、缓存和镜像依赖各有自己的许可。[Apache-2.0](vendor/LICENSE-APACHE-2.0) · [改编记录](vendor/PROVENANCE.md)
