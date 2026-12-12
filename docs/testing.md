# 测试与验收

默认按改动选择定向用例。完整接口回归、整套 Docker smoke 和完整策略矩阵仅在本轮明确授权后运行。配置模板、测试程序和合成测试夹具随源码维护。每次运行的报告、日志、截图、JUnit 和性能采样放在本机 `dist/verification/<run>/`。

## 按改动选择测试

| 改动范围 | 定向检查 | 获得全量验收授权时的入口 |
|---|---|---|
| RC 内部实现 | 对应 RC 单测，加 example 或 example 自链 | `python3 scripts/test_scope.py` |
| 单个策略的实现、配置、镜像或依赖 | 该来源目录的用例和相关根目录用例 | `python3 scripts/test_scope.py --policy <来源名>` |
| RC 与 SDK 或策略的公共契约 | 为 example 补充相应行为的用例并运行 | `python3 scripts/test_scope.py --interface` |

涉及多个来源的共享实现时，分别覆盖全部受影响来源。Docker、真实模型、ROS 和硬件各自需要对应的环境，跳过项单独记录。容器生命周期与 IPC 的检查入口见 [example](../policy/example/README.md)，隔离的 ROS 仿真见 [connector](connectors.md)。

### MuJoCo 定向检查

先按 [仿真文档](simulation.md#原生-mujoco) 准备隔离环境。运行 `python3 scripts/mujoco_native.py test`，用真实引擎和程序生成的几何体检查积分后的相机姿态与力、方块接触、执行器映射、双臂回执和只读图像。可用 `-k camera` 选测。变更涉及 MuJoCo 或共享仿真代码时，Ubuntu CI 使用 OSMesa 自动执行这组检查，无需厂商模型。

ACOne 独立场景在显式准备后运行 `python3 scripts/mujoco_native.py verify`。该检查使用实际的 SDK 进程与模型，报告保存到 `dist/verification/`。控制器、example 和自链的离线覆盖仍使用 `tests/test_example_simulation.py` 的仿真替身。两类证据分别记录。

### 选测与去重

本地来源选测由 `scripts/test_scope.py` 传递导入路径和来源名。共享文件中的 Pi05、A2、Sage、Qwen、OpenWAM 与 LLM 来源参数使用 `source_helpers.policy_case` 或 `pytest.mark.policy_source` 标记。未标记的公共用例继续运行。只想核对收集结果时，可在根目录执行下列定向命令。

```sh
RC_TEST_POLICY_FILTER=pi05 python3 -m pytest --collect-only -q tests/test_pi05_task_controls.py
RC_TEST_POLICY_FILTER=pi05,pi05_lift2 python3 -m pytest --collect-only -q tests/test_pi05_task_controls.py
```

`RC_TEST_POLICY_FILTER` 只控制带标记的节点，隔离导入还需设置 `RC_TEST_POLICY_SOURCES`。新增共享文件时检查单来源和联合选择，避免在收集时加载未选机型。

### 共享测试代码

每个 `test_*.py` 文件应能独立收集。只在单文件使用的夹具留在原处，跨文件使用的夹具和普通函数放进相应的 `*_helpers.py`。测试文件直接导入需要的符号，辅助模块不反向导入测试文件。根目录的 `tests/conftest.py` 提供通用控制器和 example 夹具。各策略独立打包的测试继续使用来源内的辅助模块，例如 `policy/a2_optimized/tests/model_fixtures.py`。

| 需要复用的内容 | 在 `tests/` 下查找 |
|---|---|
| 控制器替身、命令、回执和主机进程 | `controller_helpers.py`、`command_helpers.py`、`worker_helpers.py`、`host_helpers.py` |
| 原生链的配置、控制器和执行进程 | `chain_helpers.py`、`chain_controller_helpers.py`、`chain_worker_helpers.py` |
| example 控制器、离线策略和动作数据 | `example_helpers.py`、`example_policy_helpers.py`、`chunk_helpers.py` |
| MCP、终端和日志 | `mcp_helpers.py`、`tui_helpers.py`、`logging_helpers.py` |
| 连接器、模拟 ROS 与实际仿真器 | `connector_control_helpers.py`、`connector_proxy_helpers.py`、`robot_helpers.py`、`ros_helpers.py` |
| 录制服务、策略请求和样本 | `recording_helpers.py`、`recording_worker_helpers.py`、`recording_data_helpers.py` |

移动夹具时保留作用域、参数 ID 和退出清理。给新辅助模块补上 `scripts/release/ci_scope.py` 的 `PATH_TESTS` 映射，选取直接使用它的代表性用例。用 `python3 -m pytest --collect-only -q <文件或节点>` 比对收集结果，再单独运行使用该夹具的节点确认初始化和清理。

PR 使用 `scripts/release/ci_scope.py` 合并变更路径，分别选择 RC 专项、来源、SDK、Web 单测和浏览器 spec。文件改名按删除和新增两条路径处理。未知 RC 模块保留 example 控制器兜底。变更选择器时，使用 `tests/test_release_ci.py` 验证命中、排除项和候选证据。

| 合并的检查 | 仍保留的行为证据 |
|---|---|
| 两套 wire 的非法 JSON 输入 | `test_sdk_wire_conformance.py` 比较两套实现，`test_wire.py` 保留 socket 边界 |
| 图像类型和观察返回值 | `test_policy_v2_review.py` 覆盖非法 dtype，`test_policy_v2_offline.py` 覆盖多阶段链的非布尔结果 |
| 大量敏感字段的日志负载 | `test_table_redaction.py` 保留脱敏、字节预算与真实发送队列，`test_sdk_log_priority.py` 覆盖丢失计数 |
| 来源的重复直接调用 | 每个来源单独运行其合同。PR 在隔离 direct 成功后仅排除重复调用同一合同的 callbacks 节点，本地入口保留 |

### 故障隔离的验收

外部图像恢复记录写入失败时，RC 拒绝新增注册和租约，继续处理已有读者的释放确认。后台重试当前记录，恢复后重新开放。持续失败时退出返回非零并保留最后的恢复文件。断连、身份冲突或响应格式异常都不能证明读者已退出。用 `tests/test_external_resources.py` 验证暂时和持续故障。

文本批次只额外保留当前待收取的子回执。收取后仍按普通历史上限淘汰。结果确实丢失时，不重放命令，当前批次失败并取消余下行。退出按同一绝对期限等待，检查 `tests/test_tui_batches.py`、`tests/test_native_chain_process.py` 和 `tests/test_recording_signal.py` 中受影响的节点。

## 候选发布的验证

`scripts/release/render_verification.py` 将命令、日志、JUnit 和结果绑定到候选清单、Git 提交、运行环境与镜像摘要。为每个候选选择新的本地证据目录，传给 `--directory`。以下命令用已有制品复跑一项定向检查。

```sh
export RC_TEST_CANDIDATE=/path/to/candidate/manifest.json
evidence=dist/verification/my-candidate
mkdir -p "$evidence"
python3 scripts/release/render_verification.py --manifest "$RC_TEST_CANDIDATE" --directory "$evidence" run \
  --gate core-images --junit "$evidence/core.xml" -- python3 -m pytest --noconftest -q \
  -c policy-contract-tests/pytest.ini policy-contract-tests/test_candidate_images.py --junitxml="$evidence/core.xml"
python3 scripts/release/render_verification.py --manifest "$RC_TEST_CANDIDATE" --directory "$evidence" render
```

使用 `render --require-core` 检查核心门禁；缺失、失败或跳过的核心检查会返回非零。升级演练还需要 `RC_TEST_PREVIOUS_CANDIDATE` 指向上一份候选清单。执行方法见 [发布指南](release.md) 和 [升级流程](upgrade.md)。

## Policy v2 的两类合同

`scripts/release/check_policy.py` 提供三级检查：`--level static` 仅校验 bundle 与 AST，不导入业务代码；`--level direct` 使用普通 NumPy 图像和显式替身，在仓库外的隔离解释器（`python -I`）验证公开类；`--level ipc` 单独加入真实 POSIX 借用、释放确认和泄漏检查，需安装 `rc-policy-sdk[host]`。核心导入隔离、初始化失败、配置事务、旧绑定失效及链结果聚合有独立定向用例。来源各自保留 `tests/contract_case.py` 与直接调用测试；测试替身不等于真实模型验收。

安装契约检查包括 core 仅依赖 NumPy、`host` extra 引入 `posix-ipc`、`main.py` 与来源包导出同一个公开类，以及 Policy API v2 / bundle v2 / SDK `0.20.0` 版本边界。完整命令见 [离线执行与 Notebook](policy-offline.md#定向合同检查)，公共契约见 [策略作者规范](policy-authoring.md#链与验收边界)。
