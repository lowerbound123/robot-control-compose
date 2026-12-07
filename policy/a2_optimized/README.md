# a2_optimized

## Policy v2 与离线调用

- **公开类与能力**：`from rc_a2_optimized import A2OptimizedPolicy`（`main.py` 导出 `Policy`，两者为同一类）；来源包 `0.2.0`，`bundle_version: 2`，声明 `PolicyCapabilities(configure=True, monitor=True, observe=True, resume=True, export_config=True)`。
- **构造与注入**：`A2OptimizedPolicy(*, backend=None, backend_factory=None)`；构造器只记录依赖，模型加载、预热与执行线程在 `initialize(config, *, services)` 中建立。活动 manifest 使用 `policy_config`，独立模型设置使用 `model_config`。
- **`policy_root` 与所需图片**：相对 `model_config_path` 从 `services.policy_root` 解析；每轮 `step` 需要三路只读 RGB 图像键 `head`、`left_wrist`、`right_wrist`（`observe` 采样 `head` 用于历史视频，所有非空图片须附有限采集时间）及 14 维 `state["qpos"]`，仅支持 `execution.control_mode: qpos`。
- **控制结果**：`step` 返回 `PolicyResult(chunk, control=None)`，不主动发出 `PauseRequest` / `FinishRequest`，也不直接发送机器人动作。

安装本来源包及 `rc-policy-sdk>=0.20.0,<0.21` 后，可以在对应模型环境中使用普通 NumPy 图像调用：

```python
from pathlib import Path
from rc_a2_optimized import A2OptimizedPolicy
from rc_policy_sdk.offline import OfflinePolicySession

# config 为 schema 3 的配置字典；images 包含 head/left_wrist/right_wrist 及真实采集时间。
with OfflinePolicySession(
    A2OptimizedPolicy, config=config, source_id="a2_optimized",
    policy_root=Path("/path/to/policy/a2_optimized"),
) as session:
    result = session.step(
        state=state, action_chunk=[], images=images,
        observation_id="frame-1", consumed_actions=0, control_epoch=1,
    )
    actions = result.chunk.actions
```

- **测试与验证边界**：独立测试可使用 `A2OptimizedPolicy(backend=fake_backend)` 或 `backend_factory(model_config)` 注入替身。`tests/test_direct_contract.py` 覆盖类调用、普通图像、独立实例及失败清理，`tests/contract_case.py` 供 `check_policy.py --level direct` 仓库外隔离检查；在线镜像安装 `rc-policy-sdk[host]==0.20.0`。替身测试不替代真实模型、GPU 或机器人验收。公共生命周期与回放规则见 [策略作者规范](../../docs/policy-authoring.md) 与 [离线执行与 Notebook](../../docs/policy-offline.md)。

ACOne 视觉历史策略。默认在启动、切任务或重置后的首次预测中，先根据任务指令、三路相机、头相机历史和关节状态生成 Memory、Scene、Subtask，再用同一观测和刚生成的语言段预测 50 步动作。此后每生成 4 个新动作块，使用该块的观测在后台刷新一次语言段。

| 动作块 | 动作使用的语言条件 | 动作生成后的工作 |
| --- | --- | --- |
| 第 1 块 | 等待本轮语言生成完成 | 无 |
| 第 2～3 块 | 第 1 块生成的语言段 | 无 |
| 第 4 块 | 第 1 块生成的语言段 | 提交第一次后台刷新 |
| 第 5～7 块 | 最近完成的语言段 | 无 |
| 第 8、12、16…块 | 最近完成的语言段 | 提交本轮刷新 |

仅新预测计数。原动作队列余量充足时直接返回。每次刷新复用本轮三路图像及可选历史视频的视觉编码结果。后续动作只复用语言 token，重新编码自身观测。

A2 将选中的头相机历史帧按原顺序组成一个 uint8 视频，再整批转换为 float32 并除以 255；时间戳仍取各帧的原始索引。视觉编码器把 token 数相同的切片放入同一次 SDPA 调用，每个切片独立计算注意力，并按输入顺序拼回输出。该路径用于动作、后台语言刷新及启用的前缀 CUDA Graph。逐次执行的动作前缀在 CPU 上准备提示词、占位索引和位置编码索引。当前相机组和历史视频各缓存最近一种网格的视觉位置嵌入、旋转编码和注意力切片长度。每次重规划都编码本轮像素，同轮语言刷新可复用这些视觉特征。

首轮语言生成耗时计入首个动作请求的超时期限。解码失败或所有启用字段均为空时，首个请求报错。后续后台刷新按触发顺序执行，整段完成后才替换缓存，失败时保留上次完整结果。语言与动作共用一个模型执行线程，后续动作可以在后台预填充后或每个最多 4 个 token 的解码批次结束后插入。每批只回读一次并在第一个结束标记截断。切任务或 reset 会清空缓存、待处理刷新和计数。普通 resume 保留已完成语言与计数，并丢弃未完成刷新。每个策略实例持有自己的缓存。

首次语言生成和首个动作共用同一轮视觉特征，各自做语言模型预填充。后续后台刷新在完整动作前向中保存语言分叉点的注意力 K/V、卷积和递推状态。提示、位置和多模态槽位匹配时，语言刷新从该点继续。启用 `use_cuda_graph` 时，后端在预热期间用原逐 token 路径校验单 token 图和共享前缀的贪心输出，按可用路径执行；超出图容量的刷新使用 eager。

LIFT2 设备使用独立来源 [a2_optimized_lift2](../a2_optimized_lift2/README.md)。两个来源共用 A2 推理实现，各自加载对应机型的关节统计量和夹爪配置。

## 使用

```bash
./setup.sh --config-only
# 在 policy/a2_optimized/ 下配置 deployment.env 和 model.json
./setup.sh --policies a2_optimized
```

在 TUI 切换并启用异步调度：

```text
policy switch a2_optimized
policy a2_optimized config set execution.mode async
resume
```

模板继承 history 的 sync 调度默认值。模型权重、图像处理、去噪 CUDA Graph、动作融合和夹爪规则沿用 [qwen35_history](../qwen35_history/README.md)。模型适配、vendor 与锁文件均位于本策略目录。镜像从本目录构建，每个实例独立运行。修改 `model_config.inference.generate_language` 可以选择语言字段，空列表会关闭刷新，并允许使用原有前缀 CUDA Graph。

A2 从基础 Qwen 目录读取配置和 tokenizer，并直接从 A2 checkpoint 将权重装入目标设备。Monitor 的 `checkpoint_load_path=single_checkpoint` 表示启用了这条路径。`legacy` 表示使用兼容加载，例如旧 checkpoint 同时保存了输入和输出词表的独立权重。

## 动作块融合

`model.json` 的 `execution.pipelined` 控制是否融合，`transition.trunk_mode` 选择接点，模板沿用 `tail`。

- `close` 在旧剩余块与新块之间找全局最近点。
- `tail` 固定旧块最后一点，在新块里找最近点。按默认的 `trunk_smoothing=true`，从接点向前对齐，用指数权重融合重叠段，然后直接接上新块后续动作。

在异步调度下，独立运行的 A2 或原生链末环的 A2 会把新预测交给 RC。RC 收到回包时，用当时仍可替换的旧动作重新找接点并融合。已提交或已开始限速执行的目标保留，启用平滑时第一条可替换目标沿用旧轨迹。若旧段已无可替换动作，RC 按请求期间的执行进度裁剪新块。A2 在原生链的中间环节时，会先生成融合后的动作供后续环节处理。

这两个配置项可在运行中提交，从后续策略请求生效，保留模型、视觉历史和语言缓存。正常的 RC 配置版本和代次校验仍适用。

```text
policy a2_optimized config set model_config.execution.pipelined true
policy a2_optimized config set model_config.transition.trunk_mode close
policy a2_optimized config set model_config.transition.trunk_mode tail
policy a2_optimized config save
```

`set` 更新当前实例，`save` 写回当前模型 JSON。直接编辑模型 JSON 后，在下次加载时读取。已有部署可用 `./setup.sh --config-only` 刷新命令补全提示。旧 A2 模型文件若使用 `now`，加载前请改成 `close` 或 `tail`。重复实例使用确切实例名。

## Monitor

在 TUI 输入 `monitor a2_optimized` 可查看最近一次成功刷新的 `memory`（记忆）、`scene`（场景）和 `subtask`（子任务）。三项一起更新，每项最多显示 512 个字符。首次刷新完成前、重置后，以及本轮未启用或未生成的字段均显示为空。刷新进行中或失败时保留上次成功结果。

`model_stage=initial_language` 表示首个预测正在生成语言。`language_refresh_pending` 含运行中和排队的语言生成，`language_refresh_completed` 包含首轮成功生成，`language_refresh_error` 记录最近错误。

| 字段 | 最近一次成功记录，单位 ms |
| --- | --- |
| `action_ms` | 动作推理总耗时 |
| `action_processor_ms`、`action_prefix_ms`、`action_denoise_ms`、`action_post_ms` | 动作的输入准备、前缀、去噪和模型输出转换 |
| `action_camera_ms`、`action_history_video_ms`、`action_lm_prefill_ms` | eager 前缀中当前三路相机编码、历史视频编码、嵌入拼装与语言模型预填充。无视频时视频项为 0，前缀整图回放时三项均为 0。CUDA Event 在已有同步点后读取，CPU 准备时间计入 `action_prefix_ms` |
| `subtask_ms`、`subtask_queue_ms` | 整轮语言刷新墙钟耗时、提交至首个切片开始 |
| `subtask_prepare_ms`、`subtask_prefill_ms`、`subtask_decode_ms`、`subtask_post_ms` | 额外模板准备（复用动作输入，为 0）、预填充、逐 token 解码和文本解析 |

动作耗时继续提供原字段。语言指标覆盖配置启用的整段 Memory、Scene、Subtask。CUDA 上的预填充和解码按各执行切片计时，`subtask_ms` 还包含切片之间让给动作推理的等待。

最近一次成功刷新的 `subtask_prefix_shared` 为 1 时，后台 `subtask_prefill_ms` 为 0。分叉状态提取耗时计入该轮 `action_lm_prefill_ms`。`subtask_decode_batches` 和 `subtask_decode_graph_replays` 分别记录回读批数和实际图回放次数，包含批末提前遇到结束标记后丢弃的步骤。`subtask_decode_graph_error` 记录最近回退原因。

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

RC 按实例启动与关闭策略。开发时在 setup 加入 `--policy-dev a2_optimized` 可启用整目录覆盖。也可将覆盖文件中的 bind 改为所需的模块或子目录。单文件 bind 经宿主侧原子替换后，需重建该实例才能读取新 inode。

在已安装该版本 SDK 的 test extra 与本策略测试依赖的环境中，从独立目录执行 `python -m pytest -q tests`。这些用例使用离线测试输入。
