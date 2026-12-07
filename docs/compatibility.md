# 候选兼容性

| 组件 | 版本与运行环境 |
| --- | --- |
| RC `0.20.0` | Linux、自由线程 CPython 3.14.10t、NumPy 2、补丁版 Textual 8.2.8 |
| `rc-policy-sdk` `0.20.0` | Python ≥3.10，core 仅依赖 NumPy；`host` extra 增加 `posix-ipc`（`test` extra 供合同检查）。Policy API v2 / bundle v2 声明 SDK 约束（`>=0.20.0,<0.21`）及所需能力 |
| 内置 18 个策略来源包 `0.2.0` | 全部导出 `BasePolicy` 子类，`bundle_version: 2`、`policy_api_version: 2`，详见 [公开类清单](policy-sources.md#可安装的公开类) |
| `rc-connector-sdk` `0.1.1` | Python ≥3.10，运行依赖 NumPy、`posix-ipc` |
| `example`、`hold`、自链、`mock` | 同 Docker daemon、同 IPC anchor；按宿主架构构建候选 |
| WebUI、provider、GPU、ROS、硬件 | 按 profile 独立验证，见支持矩阵 |

## 协议与版本约束

框架配置仍为 **schema 3**，wire 与图像协议均为 1。策略配置迁移版本（`config_schema_version`）在各自 `bundle.json` 中独立声明，实例运行期 `config_version` 随配置事务单调递增。bundle v1 与旧四函数入口已明确拒绝，升级步骤见 [0.20.0 迁移说明](releases/0.20.0.md) 与 [升级与回滚](upgrade.md)。

新录制会话使用 `recording_format_version` 1，旧会话保留原始身份字段。`llm_failure` 的实时诊断使用通用事件流（需 `policy_events_v1` 能力），离线兼容导出见策略目录内的 `recording_export` 模块。

## 验证范围与 Connector 镜像

每份制品报告只对应其 SHA、镜像和实际测试环境，不将跳过或替身结果推导为其他环境通过。完整范围见 [支持矩阵](../release/support-matrix.yaml) 和 [候选发布的验证方法](testing.md#候选发布的验证)。

可选 ACOne 和 LIFT2 connector 的完整镜像可用 `python3 scripts/release/build_connector.py acone --tag rc-acone:r1` 构建（LIFT2 将来源改为 `lift2`）。构建只带入已选 ROS 消息包和 connector 代码。镜像构建、假 ROS 验证及真机认证各自独立记录结果。
