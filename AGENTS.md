# 项目约定

默认用中文交流。本项目独立维护，不从原 robot-control、deploydev 或训练仓库导入代码。**Ubuntu 是在线部署目标**，macOS 支持本地开发和原生 MuJoCo 验证。修改跨平台代码时保留 Ubuntu 的 Docker、无窗口运行和测试路径。

## 协作与提交

- 如需多智能体协作，先询问用户并确认每类工作使用的模型，再按确认结果调度，禁止自行安排。
- 用 `rg` 搜索。第三方 API 先查 Context7，无条目时查官方来源。长任务在忽略目录的 `.codex/task-state.md` 维护唯一账本，记录进度、验证结果和证据路径。
- 默认只做与本次改动直接相关的定向验收。**全量验收须用户在本轮明确允许**，详见下方[验收范围](#验收范围)。
- 用户说“提交并推送”时，默认提交当前项目全部待提交改动，包含本次聊天前已有的改动，并推送当前分支。仅在用户明确指定范围时做局部提交。遵守忽略规则，不提交 `.codex/`、运行产物、凭据或被忽略的本地配置。
- 固定远端为 `origin`，SSH 地址为 `git@github.com:lowerbound123/robot-control-compose.git`。用户要求“推送”或“提交并推送”时使用该仓库，除非用户明确要求更换。

## 部署与依赖

- 基础 `compose.yaml` 只含 `robot-control` 和 `ipc-anchor`。RC 生命周期线程管理动态容器，UI 不运行 Docker。退出和信号处理共用统一的绝对清理期限，强制清理返回非零。部署与本地覆盖见 [setup](docs/setup.md)。
- RC 使用无 ROS 的自由线程 CPython 3.14t 和 NumPy 2。mock 使用无 ROS 的 Python 3.10。ACOne 独占 ROS 2 Humble / Python 3.10 容器，[LIFT2](docs/lift2.md) 独占 ROS 1 Noetic / Python 3.10 容器。厂商备份保留原样，只构建 `ros_ws/` 下的消息包，不自动启动厂商硬件驱动。
- `hold` 和 `example` 使用 Python 3.14。`qwen35_single` 和 `qwen35_twostage` 使用 Python 3.11，可复用依赖基础镜像，各自构建运行镜像。其他策略的 Python 与依赖由对应镜像锁定。不使用 Conda。
- Policy SDK core 仅依赖 NumPy，在线 host extra 增加 `posix-ipc`，不引入 ROS、TUI 或模型框架。策略使用 Policy API v2、bundle v2、配置 schema 3。见[策略作者规范](docs/policy-authoring.md)和[来源与开发覆盖](docs/policy-sources.md)。

## 控制、回执与图像

- 只有 RC 控制线程发送动作并修改动作缓存。RC 按 `frequency_hz` 提交，设备完整发布确认后才消费目标。connector 负责查询设备状态和 FIFO 发送，不管理控制周期、控制权、动作过期或重发。UI 线程不执行 socket I/O、推理或生命周期操作。
- `take`、`pause`、`switch` 不撤销已提交给 connector 的动作。`pause` 成功后，取消更早受理且尚未分发的 `resume`、`reset`、`pose restore`、带 `--reset` 的策略切换和手动运动。保留查询、录制、普通策略切换及同一文本批次内排在暂停之后的显式运动命令。
- 按提交时的连接、控制权、动作缓存代次及操作归属处理回执。旧操作的明确发布前拒绝只作记录。当前目标被明确拒绝时暂停策略、保留连接，排空在途回执并等待双臂新反馈。部分发布、结果未知或断连走故障路径。发布成功和实际到位分别判定。见 [connector 协议](docs/connectors.md)。
- 仅在 `get_images` 请求后将图像写入 POSIX 共享内存，读者只读映射，socket 只传描述符。RC 复制并明确释放输入租约，policy 使用原 RC 图像池。各层租约独立，只有明确释放确认或相应旧执行进程树退出证明才可回收，断连和超时均不足以回收。
- 反馈年龄计入查询往返和缓存时间。相机缺帧或报错后，旧图只可用于标记最后画面的预览。任一路 policy 图像池无空槽时跳过整次观测与推理，不拼接新旧帧，持续达到 `camera_timeout_s` 时触发 RC 控制故障。

## 策略实例与配置

- 策略目录名是来源身份，运行实例另有唯一身份。每个可执行实例独占容器、host 和执行进程。原生 chain 自身不增加容器，每个环节独立实例化。重复来源按出现顺序命名为 `policyName-0`、`policyName-1` 等，复用来源目录和镜像。实例命令、monitor 和退出证明不得按来源合并。
- 显式策略切换和 `reload_all_policy` 须在整个旧组退出证明齐备后重建全组。`reload_policy` 仅重建目标实例，先证明其进程树、容器和外部 reader 已退出。其他成员的在途共享图像须独立确认释放。
- `reinitialize_policy` 在原执行进程和已加载模块中交接目标 context。先暂停并收齐读者确认，在旧绑定上 close 旧对象，再在新绑定上 initialize 新对象。初始化或提交失败后只能手动冷重试该实例。普通动作请求摘要进状态栏，逐条输出使用 TRACE。
- `config rc set` 只编辑草稿，`config rc save` 落盘，重启生效。策略配置归来源目录，保存须明确指定实例并写回来源目录。
- `policy <实例> config set` 将设置项和原始值交给策略的 `configure(self, candidate, key, raw_value, callback)` 解析。候选只可修改 `params` 和 `execution`，延迟执行 `callback("reset")` 或 `callback("reinitialize")`。普通提交保持配置引用不变，版本由两端同时确认。旧自定义命令的 `update_config` effect 继续遵守 manifest 白名单叶字段。

## MCP 与人工操作

- [MCP](docs/mcp.md) 默认只读。链应用与保存、策略命令、配置写入、[连接器切换](docs/connector-switching.md)和重试须先 `take`，完成后保留 MCP 控制权并暂停 policy。接管、归还和生命周期提交保持代次复核。policy 故障不抢夺 MCP 已持有的控制权。
- 录制开关无需接管，不改变运动、控制权或 policy 等待任务。经 MCP 执行 `record reduce` 属于文件写操作，须先接管。见[录制说明](docs/recording.md)。
- Agent 使用结构化工具。人工文本入口 `tui_command` 无需接管，按 [TUI 语义](docs/commands.md)执行。仅文本批次 FIFO 排队。真实本地 TUI 提交非空命令时清除未开始的行和等待批次，已开始的行按原生命周期收尾。禁止递归 MCP 和本地面板命令。HTTP 断连不取消批次。
- [WebUI](docs/webui.md) 使用 `expected_control` 复核 `run_id`、`control_epoch` 和 `generation`。操作完成时的状态以终态回执的 `completion_control` 为准，查询时的当前快照不能替代完成证明。

## MuJoCo 与仿真

`mujoco` 和 `isaacsim` 是可选的源码 connector。下面的命令从项目根目录运行，按任务选用。平台依赖、外部桥接和模型使用条件见[仿真接入](docs/simulation.md)。

| 目的 | 入口与边界 |
|---|---|
| Ubuntu 在线部署 | 保留 Docker 默认路径。用 `./setup.sh --policies example --connectors mock,mujoco` 准备来源，显式运行 `python3 scripts/prepare_simulation.py --engine mujoco` 转换场景。 |
| macOS / Ubuntu 原生开发 | `python3 scripts/mujoco_native.py setup` 按 `connector/mujoco/requirements.lock` 安装到独立的 `.cache/mujoco/<平台>-<架构>/`，不改 RC 环境。Ubuntu 离屏默认 OSMesa，macOS 使用 CGL。 |
| 真实引擎小场景 | `python3 scripts/mujoco_native.py test` 使用生成的几何体，可加 `-k camera` 选测。安装后可离线运行，无需厂商模型。 |
| ACOne 受管验收 | 原生场景用 `python3 scripts/mujoco_native.py prepare` 准备，随后用 `python3 scripts/mujoco_native.py verify` 验收。Ubuntu 容器验收用 `python3 scripts/verify_simulation.py --engine mujoco --mode managed`。 |
| 查看三维场景 | 准备场景后运行 `python3 scripts/mujoco_native.py serve --gui`，macOS 自动使用 `mjpython`。去掉 `--gui` 可离屏运行。 |
| 外部模式验收 | 原生启动 `python3 scripts/mujoco_native.py serve --verification`，另一个终端运行 `python3 scripts/mujoco_native.py verify --mode external`。验收会移动仿真机械臂，只连接独立的 `verify.sock`，不使用业务 `bridge.sock`。 |

- 原生和容器共用 `connector/mujoco/.cache/ACTIVE`。准备场景前核对当前使用情况，避免切换正在使用的业务场景。离线归档用 `--archive`。按需在准备时显式加 `--fast-render`，它会改变画面和场景摘要。切换后重启相应仿真进程。
- 仿真物理步频、相机采样率和 RC 控制频率相互独立。MuJoCo 积分后同步相机姿态与执行器力，慢渲染可跳过过期画面，不丢动作。外部世界重连须等待新反馈和三路新图。
- macOS 原生进程与 Linux 虚拟机内的容器不能直接共用 Unix socket 和共享内存描述符通道。分别记录原生、容器和目标机的验证结果。比较性能时注明平台与架构、渲染后端、场景摘要、画质、分辨率、实测物理步频、各路帧率、实时倍率与回执延迟。

## 验收范围

- 默认按改动选择定向单测及相关 example／自链检查。仿真替身集成见 `tests/test_example_simulation.py`，真实引擎用例见 `tests/mujoco_engine_cases.py`。两类证据分开记录。修改 CI 选测规则时核对 `scripts/release/ci_scope.py` 和 `tests/test_release_ci.py`。
- 未经用户对本轮明确允许，禁止运行全量验收，包括完整接口回归、整套 Docker smoke 和完整回归矩阵。阶段结束不自动扩大范围，不沿用此前任务的全量授权。公共契约变化仍须同步补充 example 用例。

**仅在本轮获准全量验收后**，按改动选择对应套件。详见[测试与验收](docs/testing.md)。

| 改动范围 | 获准后的入口 |
|---|---|
| RC 内部调整，策略可见接口和语义不变 | `python3 scripts/test_scope.py`。覆盖 example 和 example 自链，按改动补跑 RC 单测，不启动其他策略。 |
| 策略实现、配置、镜像或依赖 | `python3 scripts/test_scope.py --policy <来源名> ...`。共享实现变更选出所有受影响来源。 |
| RC 与 policy / SDK 公共契约，包括动作、观测、协议、配置、租约、生命周期和结果语义 | `python3 scripts/test_scope.py --interface` |

验收报告和运行证据保存在本机 `dist/verification/`。交付时说明实际运行、未执行和跳过的范围。Docker、ROS、真实模型与硬件分别按对应环境验收，跳过不计通过。mock、假 ROS 和仿真结果均不能替代真机验收。
