# 百工 A2 · ACOne 和 LIFT2

`sage_maas` 对接 ACOne，`sage_maas_lift2` 对接 LIFT2。两者共用百工标准 `maas-robot/1` WebSocket 客户端和 Python 3.11 CPU 镜像，各实例有独立的执行进程、网关会话和任务。策略使用已有 RC 观测，仅返回关节目标。模型在百工运行。

## 接入

1. 运行 `./setup.sh --config-only`，在所选来源目录的 `model.json` 中填写百工控制台给出的 `gateway`、A2 模型路由 `model`、已注册的 `robot_id` 和 `api_key`。setup 生成的私有 JSON 权限为 0600。路由可通过租户的 `GET /v1/models` 和 `GET /v1/models/<id>` 查询，核对 `act: true`、支持的机型和模型卡。模板中的空路由和身份需要替换。[百工 API 参考](https://baigong.shlab.org.cn/docs/api)
2. 核对 RC 的 `frequency_hz` 与本地 `expected_control_hz`（默认 30）。初始化会核对网关声明的频率。若模型单列双夹爪，还需确认本机开、合坐标，ACOne 模板分别为 −3.4 和 0，LIFT2 为 4.9 和 0。拆列时次序为先左后右。
3. 运行 `./setup.sh --policies sage_maas,sage_maas_lift2`。两个来源共用独立标记的 Sage CPU 镜像，复用仓库已锁定的 InternVLA MaaS 构建依赖及传输层。网关必须能从策略容器访问。HTTP(S) 或 WS(S) 基址均可填写，例如组织网关带有 `/gateway` 前缀时保留它。
4. 在 TUI 中选择对应策略，加载成功后保持暂停。

```text
policy switch sage_maas
policy sage_maas switch-task "用双臂把黑白两根线分开"
monitor sage_maas
```

同一来源出现多个实例时，百工需要分别注册可用的机器人身份。`robot_id` 中可使用 `{instance}`，例如 `lab-{instance}` 展开为 `lab-sage_maas-0`。填写的 Key 须授权对应身份与路由。

切换模型时，将另一份完整的百工配置放在该策略目录下。假设文件名为 `profiles/alternate.json`，可在 TUI 中执行以下命令。

```text
policy sage_maas switch-model profiles/alternate.json
```

路径相对于策略来源目录，也可填写容器可读的绝对路径。命令先在当前实例校验文件，校验成功后 RC 冷重载该实例，再用新配置连接网关。切换成功后保持暂停，输入 `resume` 继续执行。要让下次加载也使用这份配置，执行 `policy sage_maas config save`。已有部署可运行 `./setup.sh --config-only` 将新命令合并到本地 manifest，再重新加载策略。原有的 `config set params.model_config_path` 仍支持在当前进程内重新初始化。

## 观测、动作与会话

- 初始化按指定路由握手。RC 的 `head`、`left_wrist`、`right_wrist` 分别对应 `front`、`wrist_left`、`wrist_right`。`obs.images` 携带各视角当前的 RGB 帧，按握手的高宽等比缩放并居中补黑边。`obs.state` 携带本次实测状态。模型需要的额外传感器或未知视角会在握手时报错。
- 若握手声明 `requires.image_history`，策略按每个指定相机的采集时间和 `fps` 采样，推理等待期间也通过 RC 的观察回调继续采集。每个实例单独保存图像副本，复位和切换任务会清空历史。窗口按从早到晚排列，末帧取本次观测；回合开始时用最早可用帧向前补齐，窗口内缺采样时沿用前一帧。ACOne 模型卡的 `front: {frames: 33, fps: 2}` 对应 16 秒窗口。
- 历史放在同一条 MessagePack 消息的 `obs.image_history[角色]` 中，每个采样点为 `{"t": 采样时刻, "image": RGB数组}`。`t` 和 `obs.t` 使用同一单调时间轴，末项等于 `obs.t`，各项按 `1 / fps` 间隔排列。ACOne 路由 `SageVLA-A2_acone_new` 已用合成图像验证该格式，客户端从网关回包中解码得到 50 步、每步 14 维的有限目标。`last_image_bytes` 包含当前帧和历史帧的像素字节数。以 33 张 360 × 640 头相机历史帧和模型卡的三路当前图像计，每次约 24.2 MiB。
- 支持两种双臂绝对关节布局。仅含 `joint_pos` 时使用 RC 原生 14 列，即左六关节、左夹爪、右六关节、右夹爪。单列 `gripper` 时，握手声明 `dof=12`、`field_dims.gripper=2` 和 `action_fields=["gripper"]`。`joint_pos` 为先左后右的 12 个关节，`gripper` 为两个从 0（合）到 1（开）的值。观测按本机开合端点归一化并限制到有效区间，返回值线性映射回本机坐标。只在状态和动作布局一致、列序与模型卡匹配时使用。策略不额外阈值化夹爪。
- 出现 `incompatible` 或 `bad_obs` 时，RC 错误日志会附上网关返回的 `problems` 字段摘要，可用来定位被拒的相机角色或状态维度。
- 按序号、单调观测时间、动作模式、控制频率、每段行列数及有限值检查回包。单次回复可包含 1 至握手 horizon 行。网关负责模型内部字段和动作的转换。[百工 API 参考](https://baigong.shlab.org.cn/docs/api) · [百工机器人协议](https://baigong.shlab.org.cn/docs/client-protocol)
- 普通 `resume` 保留活动模型会话。显式 `reset` 或切任务需要网关确认 reset 后切换 episode。网关 `stop` 会在 `step()` 中返回 `FinishRequest(..., outcome="terminated")`，在线由 RC 丢弃结束轮动作、保持当前目标并暂停，再次 `resume` 建立新会话（不会上报任务成功）。断线、超时和非法回复走 RC 故障路径，预测不会自动重发。

## 查看网关请求

使用 `monitor sage_maas` 或 `monitor sage_maas_lift2`，链中填写具体实例名。面板可在等待网关回包时刷新。

| 想查看的内容 | monitor 字段 |
| --- | --- |
| 发起过几次推理 | `request_count` 从准备观测时计数，`inference_count` 仅计收到有效动作块的次数。握手、reset 和直接复用缓存均不计入。已进入发送阶段的请求失败时，`failed_requests` 加一。网关正常返回 stop 不计作失败。 |
| 当前请求等了多久 | `pending` 为 1 表示请求进行中，`pending_age_ms` 和 `pending_remaining_ms` 显示已经过的毫秒数及剩余期限。 |
| 耗时花在哪里 | `predict_ms` 为最近一次推理从准备观测到请求结束的耗时。`last_latency_ms`、`avg_latency_ms`、`median_latency_ms` 从开始发送计时，到回包处理结束。`last_resize_ms`、`last_pack_ms`、`last_response_wait_ms` 等可定位具体阶段。网关提供有效 `server_ms` 时，`last_server_ms` 显示其值，否则显示 `—`。 |
| 收发了多少数据 | `last_source_image_bytes` 和 `last_image_bytes` 分别统计本次请求所选视角缩放前后的 RGB 字节数。`last_request_bytes`、`last_response_bytes` 统计 MessagePack 请求与回复的负载字节数。 |

累计统计属于当前 Policy 对象与 context 绑定，普通 `reset()` 保留。成功切换模型或 `reinitialize` 重建对象后，新实例从零计数。

## A2 补块与异步融合

与 `a2_optimized` 一致，默认 `execution.mode=sync`、`call_every_actions=1`、`pipelined=false`、`trunk_mode=tail`。配置 `replan_every_actions=X` 时，旧块余量大于上一预测的实际行数减 X 就继续使用旧块，否则发起一次推理。默认 X 为握手 horizon 的一半向上取整，50 步时即 25。短回包不足 X 步时待其耗尽后再请求。

```text
policy sage_maas config set execution.mode async
policy sage_maas config set params.pipelined true
policy sage_maas config set params.trunk_mode tail
```

异步调度使 RC 等待推理期间仍能发布旧目标；队列耗尽时保持。启用融合后，支持延迟融合的调用返回整个新块和 SDK 的 `TrajectoryAddTransition`，RC 在回包安装时对仍可替换的旧目标融合，保留已提交和部分执行的目标。同步或未协商延迟融合时，在策略回调内使用同一算法。`tail` 匹配旧尾点，`close` 匹配两段全局最近点。`trunk_smoothing`、`max_smoothing_steps`、`exponential_factor` 和 `exponential_smoothing` 沿用 A2 配置。RC 外层推理期限应覆盖策略的 `inference_timeout_s` 及 IPC 开销。

## 独立构建与直接调用

- **公开类与能力**：`from rc_sage_maas import SagePolicy`（`main.py` 导出 `Policy`，两者为同一类）；来源包 `0.2.0`，`bundle_version: 2`，声明 `PolicyCapabilities(observe=True, monitor=True, configure=True, resume=True)`。
- **构造与注入**：`SagePolicy(*, backend_factory=None)`；构造器只记录依赖注入，网关连接与会话在 `initialize(config, *, services)` 中建立，结束时调用幂等的 `close()`。默认后端仍会访问配置的百工网关；完全无网络测试须通过 `backend_factory` 注入替身。
- **`policy_root` 与所需图片**：相对 `params.model_config_path` 从 `services.policy_root` 解析；每轮 `step()` 需要三路只读 RGB 图像键 `head`、`left_wrist`、`right_wrist`（按协议映射为 `front`、`wrist_left`、`wrist_right`，握手启用 `requires.image_history` 时 `observe()` 按采集时间与 `fps` 采样，所有非空图片须附有限采集时间）及 14 维 `state["qpos"]`，仅支持 `execution.control_mode: qpos`。
- **控制结果**：普通预测返回 `PolicyResult(chunk, control=None)`；收到网关 `stop` 时返回 `PolicyResult(chunk, control=FinishRequest(message, outcome="terminated"))`（主动终止，不表示业务成功）。
- **测试边界**：在已安装 `rc-policy-sdk[test]==0.20.0` 与本策略依赖的环境中，从本目录执行 `python -m pytest -q tests/test_direct_contract.py tests/test_callbacks.py`，或用 `python3 scripts/release/check_policy.py --path policy/sage_maas --level direct --python <env_python>` 做仓库外隔离检查。定向用例使用普通 NumPy 图像与替身后端；真实百工网关、模型效果及 IPC 租约须另行验收。公共生命周期与离线 `OfflinePolicySession` 用法见 [策略作者规范](../../docs/policy-authoring.md) 与 [离线执行与 Notebook](../../docs/policy-offline.md)。

本目录构建的在线镜像包含策略包与 `rc-policy-sdk[host]==0.20.0`。运行资源及外部服务见 `bundle.json` 的 `assets` 和本目录的 Compose 声明。在本目录运行以下命令（`RC_SDK_WHEELS` 指向发行包的 SDK wheel 目录）：

```sh
export RC_HOST_POLICY_DIR="$PWD"
export RC_SDK_WHEELS=/path/to/release/wheels
docker compose build policy
```

RC 按运行实例启动与关闭策略。开发时在 setup 加入 `--policy-dev sage_maas` 可启用整目录源码覆盖；也可将覆盖文件中的 bind 改为所需的模块或子目录。单文件 bind 经宿主侧原子替换后，需重建该运行实例才能读取新 inode。
