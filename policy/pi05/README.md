# π0.5 / LeRobot 策略

## Policy v2 与离线调用

- **公开类与能力**：`from rc_pi05_policy import Pi05Policy`（`main.py` 导出 `Policy`，两者为同一类）；来源包 `0.2.0`，`bundle_version: 2`，声明 `PolicyCapabilities(configure=True, monitor=True)`。
- **构造与注入**：`Pi05Policy(*, backend=None, backend_factory=None)`；构造器只记录依赖，模型加载、预热与执行线程在 `initialize(config, *, services)` 中建立。活动 manifest 使用 `policy_config`，独立模型设置使用 `model_config`。
- **`policy_root` 与所需图片**：相对 `model_config_path` 从 `services.policy_root` 解析；每轮 `step` 需要三路只读 RGB 图像键 `head`、`left_wrist`、`right_wrist`（按 `observations.camera_map` 映射到 checkpoint 相机名，须附有限采集时间）及 14 维 `state["qpos"]`，仅支持 `execution.control_mode: qpos`。
- **控制结果**：`step` 返回 `PolicyResult(chunk, control=None)`，不主动发出 `PauseRequest` / `FinishRequest`，也不直接发送机器人动作。

安装本来源包及 `rc-policy-sdk>=0.20.0,<0.21` 后，可以在对应模型环境中使用普通 NumPy 图像调用：

```python
from pathlib import Path
from rc_pi05_policy import Pi05Policy
from rc_policy_sdk.offline import OfflinePolicySession

# config 为 schema 3 的配置字典；images 包含 head/left_wrist/right_wrist 及真实采集时间。
with OfflinePolicySession(
    Pi05Policy, config=config, source_id="pi05",
    policy_root=Path("/path/to/policy/pi05"),
) as session:
    result = session.step(
        state=state, action_chunk=[], images=images,
        observation_id="frame-1", consumed_actions=0, control_epoch=1,
    )
    actions = result.chunk.actions
```

- **测试与验证边界**：独立测试可使用 `Pi05Policy(backend=fake_backend)` 或 `backend_factory(model_config)` 注入替身。`tests/test_direct_contract.py` 覆盖类调用、普通图像、独立实例及失败清理，`tests/contract_case.py` 供 `check_policy.py --level direct` 仓库外隔离检查；在线镜像安装 `rc-policy-sdk[host]==0.20.0`。替身测试不替代真实模型、GPU 或机器人验收。公共生命周期与回放规则见 [策略作者规范](../../docs/policy-authoring.md) 与 [离线执行与 Notebook](../../docs/policy-offline.md)。

`pi05` 加载 **LeRobot 格式的 ACOne 微调 checkpoint**，在独立的 Python 3.12 镜像中运行。策略通过 RC 读取双臂状态和三路 RGB 图像，返回 14 维关节目标；RC 控制线程提交目标，由独立 ACOne connector 发布 ROS 指令。

实现以 LeRobot **0.6.1** 为兼容目标，运行依赖在 `policy/pi05/dependencies/requirements.lock` 固定。它与 Qwen 的 Transformers 实现、依赖和镜像相互独立。当前不是 OpenPI JAX checkpoint 加载器，也不自动转换仅含 LoRA/PEFT adapter 的目录。

## 准备完整 checkpoint

把训练导出的 `pretrained_model` 完整目录放到模型挂载内，包括：

```text
models/pi05/
  pretrained_model/
    config.json
    model.safetensors
    policy_preprocessor.json
    policy_preprocessor_step_*.safetensors
    policy_postprocessor.json
    policy_postprocessor_step_*.safetensors
  tokenizer/
    tokenizer_config.json
    tokenizer.json 或 tokenizer.model
    该 tokenizer 的其他配置文件
```

处理器状态文件名以两个 processor JSON 的 `state_file` 为准，不能只拷贝模型权重。策略直接使用 checkpoint 保存的归一化/反归一化数据，不读取 Qwen 的 `stats_key` 或 `stats.json`。旧 checkpoint 没有保存 processor 时，需要在对应训练环境导出完整前后处理器；不要用空统计或其他模型的统计替代。

tokenizer 必须是训练时使用的 PaliGemma tokenizer，提前准备到本地目录。也可以将 `model.tokenizer_path` 指向完整 HF 缓存中的实际 `snapshots/<revision>` 目录；缓存的 `blobs` 和符号链接目标必须在容器中可见。完整微调权重已经包含模型参数，无需额外挂载一份 PaliGemma 基础模型权重。启动时不会从网络下载 tokenizer 或权重。

当前要求 checkpoint 声明：

- `type: "pi05"`。
- `input_features["observation.state"]` 为 14 维。
- `output_features["action"]` 为 14 维；内部 `max_action_dim=32` 的 padding 由原生模型处理。
- 三个真实相机 feature，与配置的相机映射精确对应。
- `0 < n_action_steps <= chunk_size`。
- 未启用额外 LeRobot RTC、历史视觉/状态记忆或空相机。

训练版本未知时，会按上述固定版本尝试严格加载。未知配置字段、损坏权重、missing/unexpected keys 或不完整统计数据会报错，不会静默忽略。保存的 `normalize_observation_keys` 若漏掉需要归一化的状态或相机，也会在加载模型前报错，需重新导出一致的处理器。LeRobot 0.6.1 的 PI05 专用加载覆盖函数存在吞掉权重加载异常的路径，本项目使用其基类的严格 safetensors 加载路径，保留共享权重语义并传播错误。

## 配置与构建

在实机仓库根目录运行：

```bash
./setup.sh --config-only
```

编辑 `policy/pi05/deployment.env`，例如：

```dotenv
GPU_DEVICE=0
MODELS_DIR=/实际模型目录
HF_CACHE_DIR=/实际缓存目录
```

`MODELS_DIR` 映射为 `/models`，`HF_CACHE_DIR` 映射为 `/data/huggingface`。这些宿主目录需要提前存在；相对路径以策略目录为基准。`deployment.env` 用于 Compose 插值，不是需要执行的 shell 脚本。

编辑 `policy/pi05/model.json`：

- `model.checkpoint`：容器内完整微调 checkpoint 路径。
- `model.tokenizer_path`：容器内 tokenizer 目录。
- `runtime.instruction`：任务指令。
- `observations.camera_map`：左侧固定为 `head/left_wrist/right_wrist`，右侧必须填写 checkpoint `input_features` 的真实相机名称。模板中的 `observation.images.head` 等只是示例。
- `actions.representation`：根据实际训练约定填写 `absolute` 或 `delta_joint`，见下一节。
- `model.device`：默认 `cuda`；`cpu` 可用于离线加载/接口诊断，不代表具备实时控制性能。

准备后构建：

```bash
./setup.sh --policies pi05
```

不需要修改基础 Compose 或 RC 的策略列表。构建期间安装锁定依赖，`switch` 时只加载已有镜像和本地资产。

## 关节和夹爪单位

RC 状态/目标顺序固定为：

```text
[左臂6关节, 左夹爪, 右臂6关节, 右夹爪]
```

默认 `state_scale` 全 1、`state_offset` 全 0，表示微调数据已经使用同样的 ACOne 通道顺序和单位。不要仅凭维度相同就认为模型定义相同；需核对训练数据中左右臂、关节方向和夹爪开合值。

若训练使用不同但可通过逐维仿射映射表达的单位，配置 14 维 `observations.state_scale/state_offset`：

```text
模型坐标下的状态 = RC qpos × state_scale + state_offset
RC 绝对目标 = 模型坐标下的绝对目标减去 state_offset，再除以 state_scale
```

scale 必须非零且有限。这个变换发生在归一化前、反归一化后，不替代训练统计数据；也不会自动套用 ALOHA 的关节翻转或夹爪转换。

`actions.representation="absolute"` 表示处理器输出已经是模型坐标下的绝对目标。如果 checkpoint 保存了启用的 relative/absolute processor 对，加载时会恢复它们共享的观测状态；必须保留 `absolute`，防止二次叠加。

`delta_joint` 仅用于训练时输出关节增量、但保存的后处理器没有转换回绝对值的 checkpoint。对 12 个关节加上**本次观测**对应的模型坐标状态；两个夹爪通道仍按绝对值处理，随后做上述逆映射。它不是逐步累加增量。

π0.5 不使用 Qwen 专属的夹爪 `+0.15` 修正。

## 运行时切换任务

`params.task` 为任务覆盖值，默认 `null`，使用 `model.json` 的 `runtime.instruction`。切换命令：

```text
policy pi05 switch-task "Pick up the orange cup and place it in the tray."
policy pi05 config save
```

也可通过 `policy pi05 config set params.task "新的任务"` 设置，输入 `null` 恢复模型配置中的默认指令。空文本和非字符串被拒绝。保存写回当前实例对应的 `policy.yaml`，重新加载后继续使用该任务；不改写 `model.json` 的默认指令。

切换保留已加载模型和执行进程。先收齐并丢弃旧任务的在途结果（包括旧任务错误），清除旧动作计划及 processor 临时状态，再用新任务和新观测预测；旧动作不会混入新任务的融合。已经提交给设备的动作仍按原 FIFO/发布确认规则收尾。切换需要等待在途推理安全结束，不承诺立即取消模型计算；暂停状态不会因切换任务自动恢复运动。

更新源码后先运行 `./setup.sh --config-only`，补齐旧 `policy.yaml` 的 `params.task`、`switch-task` 和 task/夹爪热更新白名单；已有参数值保留。随后重新加载对应策略实例一次。此功能不增加依赖，无需重建镜像。

## 夹爪阈值与增量

默认将新预测的两个夹爪限制在 0～5，区间内保留原值：

| 参数 | 默认值 | 含义 |
| --- | --- | --- |
| `gripper_upper_threshold` | 5.0 | g >= 此值时命中上限 |
| `gripper_upper_value` | 5.0 | 上限输出 |
| `gripper_lower_threshold` | 0.0 | 未命中上限且 g <= 此值时命中下限；null 禁用下限 |
| `gripper_lower_value` | 0.0 | 下限输出 |

```text
policy pi05 config set params.gripper_upper_threshold 5
policy pi05 config set params.gripper_upper_value 5
policy pi05 config set params.gripper_lower_threshold 0
policy pi05 config set params.gripper_lower_value 0
policy pi05 config save
```

两个 value 支持数字赋值或有正负号的字符串增量：数字 `-0.5` 表示赋值为 -0.5，字符串 `"-0.5"` 表示在本帧模型夹爪值上减 0.5，例如 `policy pi05 config set params.gripper_upper_value "+0.5"`。命中上限优先，两条规则均比较处理前的原始 g，不级联。

规则在每次后台推理提交时快照，在反归一化及单位还原后，对新预测副本处理一次，再裁剪、融合和缓存；缓存返回和旧前缀不重复累加。修改规则保留模型权重，旧代次计划清理后重新规划。增量没有额外的 0～5 限幅；0～5 来自默认赋值配置，改成增量后按所配置规则输出。原始模型输出和手臂列保持不变。

## chunk 裁剪与融合

π0.5 和两个 Qwen 策略共用 SDK 的 `AsyncChunkPolicy`：

1. 一次预测 checkpoint 的 `chunk_size` 步，取前 `n_action_steps` 步作为可执行 chunk。
2. `request_when_remaining=null` 时，阈值取可执行长度的 60% 向上取整；50 步对应剩余**少于 30 步**时提前预测下一批。也可显式填写有效阈值。
3. 新结果收集时，按发起以来实际消费的完整目标数裁去过时前缀。
4. 在 RC 实际剩余的旧 chunk 和裁剪后的新 chunk 中，按每步 14 维动作的欧氏距离找全局最近的一对点。左右夹爪使用已处理一次的机器人单位值。距离相同时优先较早的旧点，再优先较早的新点。
5. 将两个匹配点放在同一时间步，向前、向后取两段都有动作的完整重叠区。保留区间之前的旧前缀，区间内每步的 14 维动作（含双夹爪）共用同一个指数融合权重。新段权重从区间首步的 0 逐步升到末步的 1（参数为 `5.0`、`0.25`），随后接新段后缀。匹配点只计一次。重叠区只有一步时取该步新目标，旧缓存为空时直接采用有效新段。

默认配置为 sync 回调，每完整动作调用一次；可通过 `execution.mode` 和 `execution.call_every_actions` 修改 RC 的调用调度，支持 async 与任意正整数调用间隔。昂贵的模型推理仍由策略内部后台执行，是否推理由策略检查剩余动作决定。图像先复制再交给后台线程。暂停会让旧结果失效；恢复时重置模型/处理器与缓存，不重新加载权重。推理超时或失败进入现有 policy 故障处理，不能通过旧代次结果恢复动作。

## 运行

可以先在不连接机器人、不启动 RC 的情况下检查 GPU 加载和预热。以下命令在仓库根目录执行，会读取本策略 `deployment.env` 的挂载和 GPU 设置：

```bash
RC_HOST_PROJECT_ROOT="$PWD" docker compose --env-file policy/pi05/deployment.env -f policy/pi05/compose.yaml \
  run --rm --no-deps --user "$(id -u):$(id -g)" \
  -v "$PWD/policy/pi05:/workspace/policy/pi05:ro" --entrypoint python policy \
  -m rc_pi05_policy.probe --config /workspace/policy/pi05/model.json
```

此检查至少运行一次合成观测预热，成功时输出 `status: ready`、执行设备与 action 形状。它不发布 ROS 指令，也不代表真实相机内容、动作单位和任务效果已验证。检查结束会释放模型并删除临时诊断容器。

先按 [真机部署说明](../../docs/ubuntu22-amd64-from-scratch.md) 启动 RC；机器人和相机驱动由现场独立管理。RC 中执行：

```text
policy switch pi05
status
```

等待 `policy pi05 ready；等待 resume` 后检查相机、关节反馈和实际训练单位，再使用 `resume`。`pause` 暂停，`exit` 执行统一退出清理。

更换另一份配置：

```text
policy pi05 switch-model model_alt.json
```

该命令先做本地文件/格式预检，再完整卸载旧实例、创建新实例。成功后仍暂停。模型路径和统计数据仍需冷重载；任务文本与夹爪规则可按上面的方式运行时更新。

## 验证边界

测试包括共用调度与 Qwen 行为对照、模型配置预检、真实 LeRobot 保存/重载的 processor、严格权重错误、相对动作和单位转换，以及缩小网络规模后的原生 PI05 flow-matching 采样。缩小网络测试使用合成参数，仅用于验证加载和接口，不证明微调模型效果。

用户的实际 checkpoint、NVIDIA GPU、推理延迟和机器人动作需要在目标机器另行验证。镜像构建或 CPU fixture 通过不能替代这些验收。

## 推理监控

在 TUI 输入 `monitor pi05` 查看当前任务、后台预测、动作余量、裁剪和阶段耗时。再次输入可关闭面板。[π0.5 监控字段说明](../../docs/policy-monitor.md#π05-策略)

## 官方来源

- [LeRobot π0.5 文档](https://huggingface.co/docs/lerobot/pi05)
- [LeRobot v0.6.1](https://github.com/huggingface/lerobot/releases/tag/v0.6.1)
- [固定版本的模型类](https://github.com/huggingface/lerobot/blob/7e241bd630a3719a56157a497ce5d08f244784f1/src/lerobot/policies/pi05/modeling_pi05.py)
- [原生 processor 工厂](https://github.com/huggingface/lerobot/blob/7e241bd630a3719a56157a497ce5d08f244784f1/src/lerobot/policies/factory.py)
- [Physical Intelligence π0.5 研究](https://www.pi.website/blog/pi05)

## 独立构建与离线回调

本目录构建的镜像包含策略代码和已安装的 `rc-policy-sdk[host]==0.20.0`。运行资源及外部服务见 `bundle.json` 的 `assets` 和本目录的 Compose 声明。

在本目录运行以下命令，`RC_SDK_WHEELS` 指向发行包的 SDK wheel 目录。先按模板设置 `deployment.env`。

```sh
export RC_HOST_POLICY_DIR="$PWD"
export RC_SDK_WHEELS=/path/to/release/wheels
docker compose --env-file deployment.env build policy
```

RC 按实例启动与关闭策略。开发时在 setup 加入 `--policy-dev pi05` 可启用整目录覆盖。也可将覆盖文件中的 bind 改为所需的模块或子目录。单文件 bind 经宿主侧原子替换后，需重建该实例才能读取新 inode。

在已安装该版本 SDK 的 test extra 与本策略测试依赖的环境中，从独立目录执行 `python -m pytest -q tests`。这些用例使用离线测试输入。
