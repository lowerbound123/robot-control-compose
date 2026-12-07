# R1 候选范围

`Pre-submission` 标签标识 R1 更新前的基线。RC 与 policy SDK 的候选版本为 0.19.0，connector SDK 的制品修订为 0.1.1。各 wheel 版本由对应 pyproject 声明，清单从构建产物读取版本。策略的要求在 bundle.json 中，实例名由 RC 分配。

核心候选使用 Linux、同一 Docker daemon 和 IPC anchor。认证需注明架构、镜像内容 ID、CPython ABI 和实际命令。GPU、provider、ROS 和真机分别认证。完整清单见 [支持矩阵](../release/support-matrix.yaml)。开发机 pip 安装 RC 仅供开发，发布 RC 使用带 Textual 8.2.8 补丁的镜像。

本次公开提交覆盖源码。各 policy 的项目原创贡献按 CC BY-NC-SA 4.0 授权；A2、Qwen 及 Pi05 LIFT2 随附固定公开上游的来源与署名。SDK 轨迹拼接采用本项目独立实现。ARX 消息使用 BSD-3-Clause，完整厂商备份保存在操作方机器。完整候选镜像和制品按内部范围交付。[源码与第三方许可](../licenses/policy-sources.md) · [机器可读清单](../licenses/manifest.json) · [验证记录](testing.md)
