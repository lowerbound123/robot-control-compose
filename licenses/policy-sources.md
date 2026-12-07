# 公开源码与第三方许可

本项目按组件记录公开分发的依据。各 policy 目录的 `LICENSE.md` 适用于本项目原创的策略源码、测试、说明及配置模板。按 CC BY-NC-SA 4.0 分享或改编时须注明作者、保留许可链接并标明改动，限非商业用途，分发改编作品时须遵守相同方式共享条款。第三方文件保留各自的版权声明与许可。[许可全文](https://creativecommons.org/licenses/by-nc-sa/4.0/legalcode)

| 组件 | 本次采用的来源与修改 |
|---|---|
| `a2_optimized`、`a2_optimized_lift2`、`qwen35_history`、`qwen35_history_lift2` | 模型、动作去噪图和前缀图使用公开 SageVLA-A2 版本。项目适配已有 checkpoint 名称、历史观测以及推理入口。A2 的语言续写 CUDA Graph 来自本项目提交 `4678f42`。各自的 vendor 清单记录公开版本与本地改动。[公开模型](https://github.com/Sage-PhysicalAI/SageVLA-A-series/tree/3a6b7a46aa479dd0b6a3af6a59ada366b3e34dd8/src/lerobot/policies/sagevla_a2) · [公开推理与 CUDA Graph](https://github.com/Sage-PhysicalAI/SageVLA-A-series/blob/3a6b7a46aa479dd0b6a3af6a59ada366b3e34dd8/deploy/infer_sagevla_a2.py) |
| `qwen35_single`、`qwen35_twostage` | 两个入口采用公开 InternVLA-A1.5 的动作专家和优化推理，保留旧 KI/Wan checkpoint 的配置和权重名称。动作维度转换及两阶段指令处理由本项目的后端适配。[公开推理代码](https://github.com/Sage-PhysicalAI/SageVLA-A-series/tree/3a6b7a46aa479dd0b6a3af6a59ada366b3e34dd8/src/lerobot/policies/internvla_a1_5) · [兼容版本的公开补丁](https://github.com/Sage-PhysicalAI/SageVLA-A-series/tree/e6fc904f9edbfb14532e97095fc2372202517f76/src/lerobot/policies/internvla_a1_5/transformers_replace) |
| `pi05_lift2` | 从公开 InternVLA-A1 的 Pi05 重建离线推理，并独立实现动作后缀的可选有效位掩码。5 个 Transformers 补丁与公开文件逐字节相同；其中 4 个带 Apache-2.0 文件头。[Pi05 来源及逐文件摘要](https://github.com/lowerbound123/robot-control-compose/blob/develop/policy/pi05_lift2/THIRD_PARTY.md) · [A1 许可声明](https://github.com/Sage-PhysicalAI/SageVLA-A-series/blob/6c22d0d10232c3f60d05ede092a0c4400f1b64a1/README.md#license-and-citation) |
| `pi05`、各 MaaS 和 LLM 客户端、`example`、`example_chain`、`hold` | 原创适配、示例及配置按各来源的 CC BY-NC-SA 4.0 声明分发。运行依赖、远端服务、模型参数和 tokenizer 分别遵循其提供方条款。 |
| policy SDK 的 `transitions.py` | 本项目按 SDK 参数、动作契约及冻结的数值用例独立实现。公开 SageVLA 的上述三个版本均未找到对应的轨迹拼接 API。两类重叠融合、三种接续模式及保留首帧的数值行为已与替换前实现对照。[SDK 文件许可](../packages/policy-sdk/LICENSE-transitions) |

模型适配和文件提取所用的 SageVLA 上游署名为 Shanghai AI Laboratory。公开主分支和 A1.5 分支附有 CC BY-NC-SA 4.0 声明，A1 分支在 README 和包元数据中声明相同条款。保留的 Apache 文件头及随附文本记录了 Hugging Face、Physical Intelligence 等原作者的许可。[SageVLA-A2 许可](https://github.com/Sage-PhysicalAI/SageVLA-A-series/blob/3a6b7a46aa479dd0b6a3af6a59ada366b3e34dd8/LICENSE) · [InternVLA-A1.5 许可](https://github.com/Sage-PhysicalAI/SageVLA-A-series/blob/e6fc904f9edbfb14532e97095fc2372202517f76/LICENSE)

## 交付范围

公开 Git 源码包含策略、SDK 和构建所需的 5 份 ARX ROS 消息。ACOne 和 LIFT2 的消息逐文件对照了固定公开提交，两个 ROS 包分别附有 ARXrobotics 的 BSD-3-Clause 文本。完整厂商备份保留在操作方机器，Git 忽略备份目录。[厂商资料来源](https://github.com/lowerbound123/robot-control-compose/blob/develop/vendor/README.md)

模型权重、运行缓存、现场配置、密钥及录制数据均由部署方单独提供。完整候选镜像与发布包仍按内部交付范围管理。各依赖的使用和分发条件以相应版本的许可证为准。[分发清单](manifest.json)
