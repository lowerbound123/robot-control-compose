# A2 MaaS 客户端

`a2_maas` 是面向 ACOne 和 LIFT2 的 CPU 策略。每个运行实例有独立容器和 WebSocket 会话。机器人类型由 `params.robot_type` 指定，服务端按该机型的 checkpoint 统计量返回 50×14 个绝对关节目标。多个实例可连接同一个服务，各自保留视觉历史、任务和语言上下文。

## 部署

在 GPU 主机按独立服务目录的 README 启动服务。客户端需要从 policy **容器内**访问 `/v1/a2`。GPU 服务与 RC 同主机时可用模板地址，另一台主机上的服务请填写实际主机名或地址。

```sh
./setup.sh --config-only
# 编辑 policy/a2_maas/policy.yaml 中的 service_url、robot_type 和 task
./setup.sh --policies a2_maas
```

将 `service_url` 配为完整的 WebSocket URL，例如 `ws://gpu-host:8765/v1/a2`。CPU 容器通过网络读取预测，只需本来源、公共 SDK 及锁定的 Python 依赖。服务协议见 [A2 MaaS v1](PROTOCOL.md)。

在 TUI 中选择来源后，可修改和保存当前实例。更换机型或服务地址会关闭旧连接，重新初始化当前实例。连接或推理失败后，排除原因，再对该实例执行 `retry` 冷重试。

```text
policy switch a2_maas
policy a2_maas config set params.robot_type arx_lift2
policy a2_maas config set params.task "Separate the cables."
policy a2_maas config save
monitor a2_maas
resume
```

同一条链重复使用本来源时，例如 `a2_maas-0`、`a2_maas-1`，按实际实例名修改配置或打开 monitor。保存指定实例会写回共用的来源配置 `policy/a2_maas/policy.yaml`。

## 时序与动作

默认 `execution.mode: sync`、`call_every_actions: 1`、`params.replan_every_actions: 25`。当旧队列余量大于 `50 - replan_every_actions` 时直接返回已有队列。推理提交本轮 14 维关节位置、头部与双腕三路 JPEG 和选中的头部历史。槽数与步距来自当次握手。客户端以首次观察的已消费计数为原点，消费跳步时用当前头图补齐。若请求消费步为 t，选择 t−槽数×步距 至 t−步距 的有效索引并原样传输。推理等待期间可继续记录历史。新消费头图在回调内编码为自有 JPEG，重复消费步共用同一幅图。质量默认为 85，调整时 reset 清空先前编码。

新预测只处理一次第 6、13 列的夹爪。ACOne 的默认上限为 −0.8，命中时赋 0.04，下限禁用。LIFT2 的上下阈值均为 2.5，上限优先，命中上限赋 4.9，其余赋 0。四个可选设置 `params.gripper_upper_threshold`、`gripper_upper_value`、`gripper_lower_threshold`、`gripper_lower_value` 覆盖机型默认值。规则值写数值表示赋值，写带符号的字符串表示加减，例如 `policy a2_maas config set params.gripper_upper_value "+0.5"`。下限阈值 `null` 可禁用下限，`auto` 可恢复该项的机型默认值。

`params.pipelined` 默认为 false。设为 true 时采用 `params.trunk_mode` 指定的 `close` 或 `tail` 方式融合。在 RC 要求延迟融合的异步调用中，客户端返回新动作和融合配置，RC 收包时根据仍可替换的目标安装。每生成四个新块，服务端在该会话后台刷新语言。resume 保留历史、上次完整语言和刷新计数，撤销进行中的刷新。reset 和切换任务清空本会话。重初始化或重载会从新会话重新计数。

## Monitor

`history_tick` 为当前上下文记录的历史消费步数，`context_slots` 是最近一次提交的历史槽数。`generation`、`seq` 显示已确认的代次和会话序列。`pending`、`inference_count` 和 `cached_actions` 表示在途预测、已完成预测数及最近输出的剩余动作数。

`predict_ms` 为最近一次预测的客户端总耗时。`jpeg_ms` 为提交前准备 JPEG 和历史数据的耗时。`request_roundtrip_ms` 从客户端开始发出二进制请求计至收到并校验完整动作响应。`server_inference_ms`、`subtask`、`language_refresh_pending`、`language_refresh_completed`、`language_refresh_error` 来自最近的动作响应。读取 monitor 使用本地快照。超时、响应代次或序列不符、非有限动作、握手不匹配会关闭会话，`last_error` 给出故障原因；客户端不会重发已提交请求。

## 独立构建与离线回调

本目录构建的镜像包含策略代码和已安装的 `rc-policy-sdk==0.19.0`。运行资源及外部服务见 `bundle.json` 的 `assets` 和本目录的 Compose 声明。

在本目录运行以下命令，`RC_SDK_WHEELS` 指向发行包的 SDK wheel 目录。

```sh
export RC_HOST_POLICY_DIR="$PWD"
export RC_SDK_WHEELS=/path/to/release/wheels
docker compose build policy
```

RC 按实例启动与关闭策略。开发时在 setup 加入 `--policy-dev a2_maas` 可启用整目录覆盖。也可将覆盖文件中的 bind 改为所需的模块或子目录。单文件 bind 经宿主侧原子替换后，需重建该实例才能读取新 inode。

在已安装该版本 SDK 的 test extra 与本策略测试依赖的环境中，从独立目录执行 `python -m pytest -q tests`。这些用例使用离线测试输入。
