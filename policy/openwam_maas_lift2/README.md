# OpenWAM MaaS · LIFT2

`openwam_maas_lift2` 把 LIFT2 三路相机图像、当前关节位置和任务文本发给已有的 OpenWAM 服务，每次取回 32 步绝对关节目标。服务端应使用 **`arx_lift2` 归一化组**。左右夹爪（下标 6、13）沿用 pi05_lift2 的四个配置项。默认值大于等于 `2.5` 时改为 `4.9`，其余改为 `0.0`。每个新预测只处理一次夹爪，随后参与融合。

## 接入现有服务

```bash
./setup.sh --config-only
```

在本策略目录的 `deployment.env` 中填写已有模型服务的 Docker 网络名 `OPENWAM_NETWORK`，在生成的 `policy.yaml` 中填写 `params.service_url` 和 `params.task`。模板对应的网络是 `openwam-main_default`，地址是 `ws://openwam:8848`。这里的 `openwam` 是模型在该网络中的服务名。容器内的回环地址指向消费者自身。协议握手不暴露归一化组，配置地址时请核对该服务使用的机型。

准备 CPU 客户端镜像后，从 TUI 选择策略。每个实例都有自己的连接和动作缓存，模型服务由现场独立管理。

```bash
./scripts/build.sh openwam_maas_lift2
```

```text
policy switch openwam_maas_lift2
policy openwam_maas_lift2 switch-task "pick up the cup"
monitor openwam_maas_lift2
```

加载后策略保持暂停。使用 `policy openwam_maas_lift2 config save` 保存本实例的任务或参数。若同一来源在链里出现多次，使用实际实例名。

## 推理监控

在 TUI 输入 `monitor openwam_maas_lift2` 可查看当前请求阶段、客户端分阶段耗时、服务端报告的延迟、动作余量，以及最近一批左右夹爪处理前后的 32 步值。等待服务响应时面板仍可刷新。字段和复位行为见[OpenWAM MaaS 监控说明](../../docs/policy-monitor.md#openwam-maas-策略)。

## 图像、动作与时序

- 初始化用 WebSocket JSON `ping` / `pong` 核对协议 v2、`qpos`、`chunk_delta`、32 步、夹爪下标和多视角。`chunk_obs` 携带原始 14 维 `state`、任务原文 `prompt` 和三张原分辨率 RGB 图像，分别以无损 PNG 的 Base64 发送到 `head_camera`、`left_wrist_camera`、`right_wrist_camera`。服务端负责缩放、拼图、反归一化和 delta 还原。
- 默认 `sync`、`call_every_actions: 1`、`params.request_when_remaining: 0`。RC 确认消费最后一步后，策略才用新观测请求下一块，等待期间由 RC 保持目标。将余量设为 1–32 可提前请求，同时最多一个在途请求。推理期间已消费的步数从新块裁去，再按 RC 实际剩余轨迹做最近点对齐和指数融合。整块过期时使用新观测重新规划。
- `params.open_timeout_s` 默认 10 秒，`params.inference_timeout_s` 默认 50 秒。提高请求期限时，为 RC 的外层推理期限留出余量。`config set params.service_url` 会重新初始化连接，修改服务网络需冷重载实例。
- 切换任务会作废旧计划。reset 清理本实例缓存，有在途请求时关闭该连接并重新握手；其他实例保持独立。连接中断、服务报错、超时或动作形状和数值非法时，策略向 RC 报错。

```text
policy openwam_maas_lift2 config set params.request_when_remaining 4
policy openwam_maas_lift2 config save
```

## LIFT2 夹爪参数

| 参数 | 默认值 | 行为 |
|---|---:|---|
| `params.gripper_upper_threshold` | 2.5 | 大于等于该值时命中上限，优先判断。 |
| `params.gripper_upper_value` | 4.9 | 命中上限时使用的值。 |
| `params.gripper_lower_threshold` | 2.5 | 未命中上限且小于等于该值时命中下限，`null` 禁用下限。 |
| `params.gripper_lower_value` | 0.0 | 命中下限时使用的值。 |

输出值为数字时赋值，带正负号的字符串表示对该次原始预测加减偏移。例如：

```text
policy openwam_maas_lift2 config set params.gripper_upper_value "+0.5"
policy openwam_maas_lift2 config save
```

## 独立构建与直接调用

- **公开类与能力**：`from rc_openwam_maas_lift2 import OpenWAMPolicy`（`main.py` 导出 `Policy`，两者为同一类）；来源包 `0.2.0`，`bundle_version: 2`，声明 `PolicyCapabilities(monitor=True, configure=True)`。
- **构造与注入**：`OpenWAMPolicy(*, backend_factory=None)`；构造器只记录依赖注入，WebSocket 连接与后台线程在 `initialize(config, *, services)` 中建立，结束时调用幂等的 `close()`。默认后端仍会访问 `params.service_url` 指向的 OpenWAM 服务；完全无网络测试须通过 `backend_factory` 注入替身。
- **`policy_root` 与所需图片**：无本地模型文件依赖（`services.policy_root` 仍由调用方显式提供）；每轮 `step()` 需要三路只读 RGB 图像键 `head`、`left_wrist`、`right_wrist`（编码为无损 PNG Base64 发送，须附有限采集时间）及 14 维 `state["qpos"]`，仅支持 `execution.control_mode: qpos`。
- **控制结果**：`step()` 返回 `PolicyResult(chunk, control=None)`，不主动发出 `PauseRequest` / `FinishRequest`；连接中断、服务报错、超时或非法动作均抛异常上报故障。
- **测试边界**：在已安装 `rc-policy-sdk[test]==0.20.0` 与本策略依赖的环境中，从本目录执行 `python -m pytest -q tests/test_direct_contract.py tests/test_callbacks.py`，或用 `python3 scripts/release/check_policy.py --path policy/openwam_maas_lift2 --level direct --python <env_python>` 做仓库外隔离检查。定向用例使用普通 NumPy 图像与替身后端；真实 OpenWAM 服务、机型归一化核对及 IPC 租约须另行验收。公共生命周期与离线 `OfflinePolicySession` 用法见 [策略作者规范](../../docs/policy-authoring.md) 与 [离线执行与 Notebook](../../docs/policy-offline.md)。

本目录构建的在线镜像包含策略包与 `rc-policy-sdk[host]==0.20.0`。运行资源及外部服务见 `bundle.json` 的 `assets` 和本目录的 Compose 声明。在本目录运行以下命令（`RC_SDK_WHEELS` 指向发行包的 SDK wheel 目录，先按模板设置 `deployment.env`）：

```sh
export RC_HOST_POLICY_DIR="$PWD"
export RC_SDK_WHEELS=/path/to/release/wheels
docker compose --env-file deployment.env build policy
```

RC 按运行实例启动与关闭策略。开发时在 setup 加入 `--policy-dev openwam_maas_lift2` 可启用整目录源码覆盖；也可将覆盖文件中的 bind 改为所需的模块或子目录。单文件 bind 经宿主侧原子替换后，需重建该运行实例才能读取新 inode。
