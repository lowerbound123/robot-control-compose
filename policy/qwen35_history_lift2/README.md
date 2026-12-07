# qwen35_history_lift2

## Policy v2 与离线调用

- **公开类与能力**：`from rc_qwen35_history_lift2 import Qwen35HistoryLift2Policy`（`main.py` 导出 `Policy`，两者为同一类）；来源包 `0.2.0`，`bundle_version: 2`，声明 `PolicyCapabilities(configure=True, monitor=True, observe=True, resume=True, export_config=True)`。
- **构造与注入**：`Qwen35HistoryLift2Policy(*, backend=None, backend_factory=None)`；构造器只记录依赖，模型加载、预热与执行线程在 `initialize(config, *, services)` 中建立。活动 manifest 使用 `policy_config`，独立模型设置使用 `model_config`。
- **`policy_root` 与所需图片**：相对 `model_config_path` 从 `services.policy_root` 解析；每轮 `step` 需要三路只读 RGB 图像键 `head`、`left_wrist`、`right_wrist`（`observe` 采样 `head` 用于历史视频，所有非空图片须附有限采集时间）及 14 维 `state["qpos"]`，仅支持 `execution.control_mode: qpos`。
- **控制结果**：`step` 返回 `PolicyResult(chunk, control=None)`，不主动发出 `PauseRequest` / `FinishRequest`，也不直接发送机器人动作。

安装本来源包及 `rc-policy-sdk>=0.20.0,<0.21` 后，可以在对应模型环境中使用普通 NumPy 图像调用：

```python
from pathlib import Path
from rc_qwen35_history_lift2 import Qwen35HistoryLift2Policy
from rc_policy_sdk.offline import OfflinePolicySession

# config 为 schema 3 的配置字典；images 包含 head/left_wrist/right_wrist 及真实采集时间。
with OfflinePolicySession(
    Qwen35HistoryLift2Policy, config=config, source_id="qwen35_history_lift2",
    policy_root=Path("/path/to/policy/qwen35_history_lift2"),
) as session:
    result = session.step(
        state=state, action_chunk=[], images=images,
        observation_id="frame-1", consumed_actions=0, control_epoch=1,
    )
    actions = result.chunk.actions
```

- **测试与验证边界**：独立测试可使用 `Qwen35HistoryLift2Policy(backend=fake_backend)` 或 `backend_factory(model_config)` 注入替身。`tests/test_direct_contract.py` 覆盖类调用、普通图像、独立实例及失败清理，`tests/contract_case.py` 供 `check_policy.py --level direct` 仓库外隔离检查；在线镜像安装 `rc-policy-sdk[host]==0.20.0`。替身测试不替代真实模型、GPU 或机器人验收。公共生命周期与回放规则见 [策略作者规范](../../docs/policy-authoring.md) 与 [离线执行与 Notebook](../../docs/policy-offline.md)。

正式的独立 policy 来源，使用 LIFT2 的状态/动作统计量和夹爪输出规则。本目录独立持有入口、`src/rc_qwen35_history_lift2/` 业务实现、`vendor/` 模型源码、manifest、模型配置与部署配置；历史和调度行为与原 history 保持一致。每个运行实例仍独占容器、host、执行进程、Policy 对象和 context 绑定。

## 归一化与夹爪

固定读取本策略所选 checkpoint 的 `stats.json["arx_lift2"]`，按左臂 6 维、左夹爪 1 维、右臂 6 维、右夹爪 1 维拼接：

- 输入状态使用 `states.*.position` 的统计量归一化。
- 模型输出逆重排后，使用 `actions.*.position` 的统计量反归一化。统计量不与状态混用。
- 归一化方式遵循该 checkpoint 的 `train_config.json`；`mean_std` 时分别执行 `(state - mean) / (std + 1e-6)` 和 `action * (std + 1e-6) + mean`。仍支持训练配置的 `q01_q99`。

LIFT2 schema 保留 history 模型的 32 维布局，两个夹爪在模型第 7、15 维。恢复原生 14 维后，delta 模式只对 12 个手臂关节加回当前状态；夹爪保持绝对值。初始化、修改模型配置和 `switch-model` 都检查 LIFT2 统计量，缺少或不合法时直接报错，不回退到 `arx_acone`，也不从其他 checkpoint 借用统计量。

每次新推理完成后、轨迹融合前，处理新预测副本的两个夹爪列（从 0 开始的第 6、13 维）：

- 夹爪值大于等于 `params.gripper_upper_threshold`（x1，默认 `2.5`）：输出 `params.gripper_upper_value`（y1，默认 `4.9`）。
- 未命中上限且小于等于 `params.gripper_lower_threshold`（x2，默认 `2.5`）：输出 `params.gripper_lower_value`（y2，默认 `0.0`）；x2 为 `null` 时禁用下限。
- 均未命中时保留原值；阈值相等或范围重叠时上限优先，因此默认恰好等于 `2.5` 时输出 `4.9`。

两条规则使用同一个处理前的夹爪值，不会把替换后的 y1 再交给下限处理。y 为数字时赋值，为 `"+0.5"` / `"-0.5"` 这类字符串时加减该帧原始预测值。这个步骤不修改已反归一化的 12 个手臂关节或原始模型数组；仅在新推理完成时处理一次，再与已处理旧动作融合，缓存与旧前缀不重复累加。融合使用处理后的夹爪参与接续点计算和插值，之后不再阈值化。原 `qwen35_history` 使用相同四参数规则，但保留自身 ACOne 统计量和默认值。RC 的设备限速仍在后续发送阶段执行。

## 配置与使用

```bash
./setup.sh --policies qwen35_history_lift2 --connectors mock
```

核对本目录自己的 `deployment.env` 与 `model.json`。本目录的 Dockerfile 从锁定的依赖和公开源码构建 LIFT2 专用镜像。

`model.json` 支持 `inference.generate_language: ["Memory", "Scene", "Subtask"]`，设为 `[]` 关闭。
这是模型冷配置，修改后用 `switch-model model.json` 重载当前实例。开启时前缀采用普通执行，去噪 CUDA Graph 仍可使用。
monitor 的 `subtask` 显示最近成功预测的 Subtask；未启用、未生成、缺少该字段或 `reset()` / `close()` 后返回空字符串，预热文本不展示。

本策略仍要求 `qwen3_5_context_video_ki` 类型的 history 模型，且其 `stats.json` 必须含 `arx_lift2`。历史采样和任务文本约定沿用原 history，不会自动更换模型或适配参考仓库中的旧 `qwen3_5vla_ki` 权重。依赖镜像可继续共用；源码仅挂载本目录的 `src/` 和 `vendor/`，无需为归一化切换安装新依赖。

`execution.mode` 和 `execution.call_every_actions` 只控制 RC 如何调用策略。策略在输入剩余动作数大于 `50-model_config.execution.replan_every_actions` 时原样返回，否则完成一次推理；`model_config.execution.pipelined` 只控制是否融合新旧 chunk。外部 async 时 RC 继续消费缓存，回包后由 RC 裁掉已消费前缀。

RC 中可独立选择和配置：

```text
policy switch qwen35_history_lift2
policy qwen35_history_lift2 config show
policy qwen35_history_lift2 config set params.task "新的任务"
policy qwen35_history_lift2 config set params.gripper_upper_threshold 3.5
policy qwen35_history_lift2 config set params.gripper_upper_value 4.9
policy qwen35_history_lift2 config set params.gripper_lower_threshold 2.0
policy qwen35_history_lift2 config set params.gripper_lower_value 0.0
policy qwen35_history_lift2 config save
```

四个夹爪参数保存在本目录 `policy.yaml`，y 接受有限数字或带正负号的小数/科学计数法字符串，增量相加也须在 float32 有限范围内；只有下限阈值允许 `null`。热更新不重载模型、不清空历史；
RC 配置提交推进代次后，策略丢弃旧代次的剩余计划和在途预测，从新观测重新规划并应用新规则。
已经提交给 connector 的动作不撤回。重复实例使用精确实例名。
已有旧名称配置须先按[参数改名升级说明](../../docs/history-policy-configuration.md#夹爪参数改名升级)迁移；新旧名称不混用。
ACOne 和 LIFT2 使用同一个 RC 控制周期，统一配置为30Hz；修改 RC 频率需重启 RC。

切换完成后保持暂停；确认设备、模型和任务后再显式 `resume`。`switch-task`、`switch-model`、monitor、重初始化和重载接口与原 history 相同，也可将本来源放入原生 chain。切换 connector 不会自动替换 policy。

普通 `pause → resume` 和 MCP 接管后归还保留视觉历史；显式 `reset` 在复位目标完整发布确认后清空历史，清理完成才返回成功，并保持暂停。详见[暂停、恢复与复位](../../docs/history-policy-configuration.md#暂停恢复与复位)。

用 `monitor qwen35_history_lift2` 打开策略面板，可查看模型/任务、推理阶段与耗时、历史帧、动作缓存、请求等待、裁剪、CUDA Graph 路径和最近错误。两个 history 来源都提供 `left_gripper_raw` 和 `right_gripper_raw`，以列表字符串显示最近一次成功推理的完整左右夹爪序列。数值取反归一化后、应用夹爪规则和轨迹融合前的第 6、13 列。缓存直返保留原序列，初始或 reset 后为 `[]`。详见[策略监控说明](docs/runtime.md#策略监控)。

## 定向验证

`tests/test_qwen35_history_lift2.py` 覆盖阈值边界、手臂值保留、原始输入保留、缓存不重复处理、原策略隔离、同步/流水线调用、独立配置和镜像复用，以及替换 GPU 后端的真实 RC/worker/example 自链。

`tests/test_qwen35_history_lift2_normalization.py` 使用刻意不同的 ACOne/LIFT2 状态与动作统计量，验证数据组选择、错误预检、模型切换以及真实 CPU 变换的归一化/逆重排/反归一化/delta 还原。测试不加载真实模型或连接硬件。

## TUI 模型参数与保存

所有模型 JSON 叶字段支持 `policy <实例> config set model_config.<section>.<field> <值>`。
`config show` 展示本实例内存快照，`config save` 写回当前模型 JSON 和策略 manifest；其他实例的内存配置不受影响。
参数生效方式、接近点融合和裁剪计数见[统一说明](../../docs/history-policy-configuration.md)。

## 模型实现与许可

本策略使用固定版本的公开 SageVLA-A2 实现，保留 qwen3_5_context_video_ki checkpoint 和原模型配置入口。文件级来源与改动见 [清单](vendor/SOURCE_MANIFEST.json)，使用和分发条件见 [LICENSE.md](LICENSE.md)。

## 独立构建与离线回调

本目录构建的镜像包含策略代码和已安装的 `rc-policy-sdk[host]==0.20.0`。运行资源及外部服务见 `bundle.json` 的 `assets` 和本目录的 Compose 声明。

在本目录运行以下命令，`RC_SDK_WHEELS` 指向发行包的 SDK wheel 目录。先按模板设置 `deployment.env`。

```sh
export RC_HOST_POLICY_DIR="$PWD"
export RC_SDK_WHEELS=/path/to/release/wheels
docker compose --env-file deployment.env build policy
```

RC 按实例启动与关闭策略。开发时在 setup 加入 `--policy-dev qwen35_history_lift2` 可启用整目录覆盖。也可将覆盖文件中的 bind 改为所需的模块或子目录。单文件 bind 经宿主侧原子替换后，需重建该实例才能读取新 inode。

在已安装该版本 SDK 的 test extra 与本策略测试依赖的环境中，从独立目录执行 `python -m pytest -q tests`。这些用例使用离线测试输入。
