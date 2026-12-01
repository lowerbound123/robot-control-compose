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

同一来源出现多个实例时，百工需要分别注册可用的机器人身份。`robot_id` 中可使用 `{instance}`，例如 `lab-{instance}` 展开为 `lab-sage_maas-0`。填写的 Key 须授权对应身份与路由。可用 `policy <实例> config set params.model_config_path <文件>` 给当前实例重初始化配置；保存使用 `policy <实例> config save`。修改已有 JSON 后，对同一路径执行上述 set 也会重新读取。

## 观测、动作与会话

- 初始化按指定路由握手。RC 的 `head`、`left_wrist`、`right_wrist` 分别对应 `front`、`wrist_left`、`wrist_right`。一次观测发送所需视角和当前状态。RGB 图像按握手的高宽等比缩放并居中补黑边，随后编码成独立的请求字节。模型需要的额外传感器或未知视角会在握手时报错。
- 支持两种双臂绝对关节布局。仅含 `joint_pos` 时使用 RC 原生 14 列，即左六关节、左夹爪、右六关节、右夹爪。单列 `gripper` 时，`joint_pos` 为先左后右的 12 个关节，`gripper` 为两个从 0（合）到 1（开）的值。观测按本机开合端点归一化并限制到有效区间，返回值线性映射回本机坐标。只在状态和动作布局一致、列序与模型卡匹配时使用。策略不额外阈值化夹爪。
- 按序号、单调观测时间、动作模式、控制频率、每段行列数及有限值检查回包。单次回复可包含 1 至握手 horizon 行。网关协议负责模型内部的字段和动作转换；观测发送当前三路中要求的视角，没有项目私有 `/v1/a2` 的历史帧字段。[百工机器人协议](https://baigong.shlab.org.cn/docs/client-protocol)
- 普通 resume 保留活动模型会话。显式 reset 或切任务需要网关确认 reset 后切换 episode。网关 `stop` 会终止当前回合，RC 丢弃结束轮动作并保持当前目标，再次 resume 建立新会话。断线、超时和非法回复走 RC 故障路径，预测不会自动重发。网关 `stop` 不会上报任务成功。

## A2 补块与异步融合

与 `a2_optimized` 一致，默认 `execution.mode=sync`、`call_every_actions=1`、`pipelined=false`、`trunk_mode=tail`。配置 `replan_every_actions=X` 时，旧块余量大于上一预测的实际行数减 X 就继续使用旧块，否则发起一次推理。默认 X 为握手 horizon 的一半向上取整，50 步时即 25。短回包不足 X 步时待其耗尽后再请求。

```text
policy sage_maas config set execution.mode async
policy sage_maas config set params.pipelined true
policy sage_maas config set params.trunk_mode tail
```

异步调度使 RC 等待推理期间仍能发布旧目标；队列耗尽时保持。启用融合后，支持延迟融合的调用返回整个新块和 SDK 的 `TrajectoryAddTransition`，RC 在回包安装时对仍可替换的旧目标融合，保留已提交和部分执行的目标。同步或未协商延迟融合时，在策略回调内使用同一算法。`tail` 匹配旧尾点，`close` 匹配两段全局最近点。`trunk_smoothing`、`max_smoothing_steps`、`exponential_factor` 和 `exponential_smoothing` 沿用 A2 配置。RC 外层推理期限应覆盖策略的 `inference_timeout_s` 及 IPC 开销。
