# 候选兼容性

| 组件 | 合同及环境 |
| --- | --- |
| RC 0.19.0 | Linux、自由线程 CPython 3.14.10t、NumPy 2、补丁版 Textual 8.2.8 |
| rc-policy-sdk 0.19.0 | Python ≥3.10，运行依赖 NumPy、posix-ipc。bundle v1 指定版本要求及所需能力 |
| rc-connector-sdk 0.1.1 | Python ≥3.10，运行依赖 NumPy、posix-ipc |
| example、hold、自链、mock | 同 Docker daemon、同 IPC anchor；按宿主架构构建候选 |
| WebUI、provider、GPU、ROS、硬件 | 按 profile 独立验证，见支持矩阵 |

框架配置仍为 schema 3。wire 和图像协议均为 1。策略配置集版本在 bundle 中声明，实例 config_version 随实例事务变化。新录制会话使用 recording_format_version 1，旧会话保留原始身份字段。llm_failure 的实时诊断使用通用事件流，离线兼容导出见策略目录内的 recording_export 模块。

每份制品报告只对应其 SHA、镜像和环境。完整范围见 [支持矩阵](../release/support-matrix.yaml) 和 [候选发布的验证方法](testing.md#候选发布的验证)。

可选 ACOne 和 LIFT2 connector 的完整镜像可用 `python3 scripts/release/build_connector.py acone --tag rc-acone:r1` 构建。LIFT2 将来源改为 lift2。构建只带入已选 ROS 消息包和 connector 代码。镜像构建、假 ROS 验证及真机认证各自记录结果。
