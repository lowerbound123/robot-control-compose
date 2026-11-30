# A2 MaaS v1

每条 WebSocket 连接独占一个会话。单条消息为一个二进制 MessagePack map，字段名为字符串。端点为 `/v1/a2`，默认端口 8765。消息按序应答，每会话最多一个在途请求。

| 方向 | type | 必填内容 |
| --- | --- | --- |
| 客户端 → 服务端 | `hello` | `protocol="a2-maas/1"`、`robot_type`，取 `arx_acone` 或 `arx_lift2` |
| 服务端 → 客户端 | `ready` | 同样的 `protocol`、`robot_type`，以及 `generation=0`、`action_space="absolute_qpos"`、`chunk_size=50`、`action_dim=14`、正整数 `history_slot_count`、`history_slot_stride` |
| 客户端 → 服务端 | `predict` | `generation`、`seq`、非空 `task`、14 个有限数值的数组 `qpos`、`images`、`history` |
| 服务端 → 客户端 | `actions` | 原 `generation`、`seq`，以及 `actions` 和 `monitor` |
| 客户端 → 服务端 | `reset` 或 `resume` | 新 `generation` 和新 `seq` |
| 服务端 → 客户端 | `ack` | 已完成的 `op`（reset 或 resume），原 `generation` 和 `seq` |
| 服务端 → 客户端 | `error` | `message` 为可读错误，已知时带原 `generation` 和 `seq`；终止连接 |

`seq` 从 1 开始，所有 predict/reset/resume 共享连续序列。预测使用当前代次，reset/resume 各将代次加一，收到确认后才可提交下一次预测。reset 清空该会话；resume 保留完整语言段及新预测块计数，撤销未完成语言刷新。断开连接会销毁该会话。任何故障都不重发预测。

`images` 是以 `head`、`left_wrist`、`right_wrist` 命名的三张 RGB JPEG 的二进制数据。`history` 是按消费步索引升序排列的 `{index, jpeg}` 列表，冷启动时可为空；索引为非负整数，帧数至多为握手返回的槽数。服务端解码到 RGB，再按 checkpoint 处理当前帧和历史帧。`actions` 是固定 2800 字节的 MessagePack bin，按小端 float32、C 行序编码 50×14 个有限的绝对关节目标。夹爪修正及轨迹融合由客户端和 RC 完成。

`monitor` 报告本次成功动作的 `server_inference_ms` 和当前会话的 `subtask`、`language_refresh_pending`、`language_refresh_completed`、`language_refresh_error`。服务端独立推进后台刷新，客户端展示最近收到的快照。单帧 WebSocket 消息上限为 64 MiB。
