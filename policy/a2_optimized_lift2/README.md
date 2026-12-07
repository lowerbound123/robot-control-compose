# a2_optimized_lift2

## Policy v2 与离线调用

- **公开类与能力**：`from rc_a2_optimized_lift2 import A2OptimizedLift2Policy`（`main.py` 导出 `Policy`，两者为同一类）；来源包 `0.2.0`，`bundle_version: 2`，声明 `PolicyCapabilities(configure=True, monitor=True, observe=True, resume=True, export_config=True)`。
- **构造与注入**：`A2OptimizedLift2Policy(*, backend=None, backend_factory=None)`；构造器只记录依赖，模型加载、预热与执行线程在 `initialize(config, *, services)` 中建立。活动 manifest 使用 `policy_config`，独立模型设置使用 `model_config`。
- **`policy_root` 与所需图片**：相对 `model_config_path` 从 `services.policy_root` 解析；每轮 `step` 需要三路只读 RGB 图像键 `head`、`left_wrist`、`right_wrist`（`observe` 采样 `head` 用于历史视频，所有非空图片须附有限采集时间）及 14 维 `state["qpos"]`，仅支持 `execution.control_mode: qpos`。
- **控制结果**：`step` 返回 `PolicyResult(chunk, control=None)`，不主动发出 `PauseRequest` / `FinishRequest`，也不直接发送机器人动作。

安装本来源包及 `rc-policy-sdk>=0.20.0,<0.21` 后，可以在对应模型环境中使用普通 NumPy 图像调用：

```python
from pathlib import Path
from rc_a2_optimized_lift2 import A2OptimizedLift2Policy
from rc_policy_sdk.offline import OfflinePolicySession

# config 为 schema 3 的配置字典；images 包含 head/left_wrist/right_wrist 及真实采集时间。
with OfflinePolicySession(
    A2OptimizedLift2Policy, config=config, source_id="a2_optimized_lift2",
    policy_root=Path("/path/to/policy/a2_optimized_lift2"),
) as session:
    result = session.step(
        state=state, action_chunk=[], images=images,
        observation_id="frame-1", consumed_actions=0, control_epoch=1,
    )
    actions = result.chunk.actions
```

- **测试与验证边界**：独立测试可使用 `A2OptimizedLift2Policy(backend=fake_backend)` 或 `backend_factory(model_config)` 注入替身。`tests/test_direct_contract.py` 覆盖类调用、普通图像、独立实例及失败清理，`tests/contract_case.py` 供 `check_policy.py --level direct` 仓库外隔离检查；在线镜像安装 `rc-policy-sdk[host]==0.20.0`。替身测试不替代真实模型、GPU 或机器人验收。公共生命周期与回放规则见 [策略作者规范](../../docs/policy-authoring.md) 与 [离线执行与 Notebook](../../docs/policy-offline.md)。

LIFT2 的 A2 视觉历史策略。默认在启动、切任务或重置后的首次预测中，先根据任务指令、三路相机、头相机历史和关节状态生成 Memory、Scene、Subtask，再用同轮观测和生成的语言预测 50 步动作。每完成四个新动作块，策略使用该轮视觉特征在后台刷新语言。每个实例独立持有模型、视觉历史、语言缓存和动作队列。

状态归一化与动作反归一化均读取 checkpoint 的 `stats.json["arx_lift2"]`。加载、切换模型和配置修改时都校验这组统计量。输出按 LIFT2 的 14 维关节顺序还原。左右夹爪在第 6、13 列（从 0 计），新预测值大于等于 2.5 时默认输出 4.9，小于 2.5 时默认输出 0。可用本实例的四个 `params.gripper_*` 设置调整阈值、赋值或增量。

## 部署与使用

```sh
./setup.sh --config-only
# 在 policy/a2_optimized_lift2/ 下配置 deployment.env 和 model.json
./setup.sh --policies a2_optimized_lift2
```

在已配置 LIFT2 connector 的 RC 中选择策略。模板采用同步调度，以下命令选择异步运行并启用动作融合。

```text
policy switch a2_optimized_lift2
policy a2_optimized_lift2 config set execution.mode async
policy a2_optimized_lift2 config set model_config.execution.pipelined true
policy a2_optimized_lift2 config set model_config.transition.trunk_mode tail
policy a2_optimized_lift2 config save
monitor a2_optimized_lift2
resume
```

该来源独立配置、保存和运行，其镜像直接包含 LIFT2 的模型适配与锁定依赖。两者使用相同的单次 checkpoint 加载、FLA、去噪 CUDA Graph、等长视觉注意力合批、历史帧批量转换和 eager 前缀缓存。异步融合支持 `close` 或 `tail`，RC 在回包安装时从首个可替换目标重新匹配。Monitor 显示最近一次成功刷新的 `memory`、`scene` 和 `subtask`，以及动作与语言刷新的分段耗时，见 [A2 Monitor](../a2_optimized/README.md#monitor)。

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

RC 按实例启动与关闭策略。开发时在 setup 加入 `--policy-dev a2_optimized_lift2` 可启用整目录覆盖。也可将覆盖文件中的 bind 改为所需的模块或子目录。单文件 bind 经宿主侧原子替换后，需重建该实例才能读取新 inode。

在已安装该版本 SDK 的 test extra 与本策略测试依赖的环境中，从独立目录执行 `python -m pytest -q tests`。这些用例使用离线测试输入。
