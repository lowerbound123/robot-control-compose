# Schema 3 部署准备

连接配置与升级见 [connector 热切换](connector-switching.md)。`./setup.sh --config-only` 增补公共policy切换配置和缺失连接模板，保留既有设备配置及 profile 文件；旧内联 `robot.backend` 必须先手动迁移。

## 配置和镜像

```bash
# 首次准备宿主 python3 的 YAML 依赖
python3 -m pip install --require-hashes --only-binary=:all: -r requirements/setup.lock
# 首次仅部署 hold + mock
./setup.sh --policies hold --connectors mock
./scripts/compose.sh build ipc-anchor robot-control
# 已有基础镜像时，更新指定策略
./setup.sh --policies my_policy,qwen35_twostage
./setup.sh --config-only
# ACOne 或 ROS 模拟器部署时，显式构建 ROS connector。
./setup.sh --policies example --connectors acone
```

setup 直接使用 PATH 上的 `python3`（3.9 或更高版本）和 Docker CLI。也可用 `SETUP_PYTHON` 指定宿主解释器。若所选解释器缺少 `ruamel.yaml==0.19.1` 或版本不匹配，setup 会在写入配置前退出，并显示使用该解释器安装锁定依赖的命令。

升级 RC 的自由线程运行时可单独执行 `./scripts/compose.sh build robot-control`，在下一次创建 RC 容器时生效。用以下命令可在新镜像中核对版本及原生依赖加载后的 GIL 状态。预期最后一项为 `False`。

```bash
./scripts/compose.sh run --rm --no-deps robot-control python3 -c 'import sys, numpy, scipy; from robot_control import controller, mcp_server, tui; print(sys.version, numpy.__version__, scipy.__version__, sys._is_gil_enabled())'
```

正式 `policy.yaml` 是发现依据，`.example` 只是补齐缺失配置的模板；只有模板时目录显示 needs_config。无效目录会显示原因。通用校验不解释 provider、model.json、GPU 或 HF 业务字段，真正业务校验由目标策略执行。

setup 先合并、验证，再以原子写入更新本机文件。既有值保留，发生变更的文件备份到 `.setup/backups/`，权限为 0600。配置、密钥、输出与运行账本都被 Git 和镜像构建上下文忽略。

每个策略的 `compose.yaml` 只能有一个 `policy` 服务，必须显式指定 image。setup 对 build 声明构建镜像，直接复用已准备好的本地镜像，仅对缺少的预构建镜像执行 pull。相同 image tag 只有在 Dockerfile 内容、context、args、target 与其他有效输入一致时才能去重；不同输入报错。两个 Qwen 各有完整 build 声明与依赖锁，通过内容相同的私有依赖上下文共享镜像；单独选择 twostage 不依赖 single 的文件。

运行期间只使用准备好的本地 image ID。模型权重与外部 mount 目录应提前准备，setup 不下载权重、不访问供应商、不验证真实推理。

显式传入 `--policies` 时，setup 只准备所选策略镜像；同时传入 `--connectors` 才额外构建指定 connector。RC 和 ipc-anchor 由部署复用，首次部署或基础镜像依赖变更时，可执行 `./scripts/compose.sh build ipc-anchor robot-control`。省略 `--policies` 时，setup 构建两个基础镜像和所有有效策略，connector 默认为 `mock`。设备参数位于 `connector/<source>/devices/`，setup 只创建缺失模板，不覆盖已有设备配置。旧 `robot.backend` 必须按 [connector 迁移说明](connectors.md) 改为实例引用。RC 本身不再包含 ROS，切换 policy 不会重启 connector。

### Qwen 内核镜像增量升级

六个策略共用两个镜像。`qwen35_single`、`qwen35_twostage` 使用 `robot-control-compose-qwen35:local`。两个 history 和两个 A2 来源使用 `robot-control-compose-qwen35-history:local`。各 Dockerfile 在 Torch/CUDA 基础依赖之后读取独立的 `kernels/kernels.lock`。FLA 0.6.0 和 causal-conv1d 1.7.0 使用校验过 SHA256 的 wheel；后者匹配 Linux x86_64、CPython 3.11、Torch 2.10 和 CUDA 12。

已有上述本地运行镜像时，可从现有标签一次性增量升级。按需要执行对应的一行。构建会先核对底座内的基础依赖锁，跳过原 wheelhouse 和 Torch/CUDA 安装，并把产物写回该共享标签。

```bash
./scripts/build.sh qwen35_single --build-arg QWEN_RUNTIME_BASE=robot-control-compose-qwen35:local
./scripts/build.sh a2_optimized --build-arg QWEN_RUNTIME_BASE=robot-control-compose-qwen35-history:local
```

首次构建或基础锁不匹配时，省略 `--build-arg`，由 Docker 按完整配方复用可用缓存。反复测试同一升级时，可先用 `docker tag` 为升级前的镜像保留一个固定标签，再将该标签作为 `QWEN_RUNTIME_BASE`。已加载的策略在下一次 `reload_policy <实例名>` 或策略切换时使用新镜像。

## Git 文件约定

`.gitignore` 按目录用途匹配，不需要为每个新策略、connector 或 Compose 覆盖文件追加名字：

| 文件位置 | Git 行为 |
| --- | --- |
| 根目录及 policy/connector 来源目录的 `compose.yaml/yml`、`compose.*.yaml/yml` | 作为共享构建、启动声明提交 |
| policy/connector 来源目录的 `pyproject.toml`、`src/`、`vendor/`、`dependencies/` | 作为源码提交，包含 schema、来源清单和补丁校验清单 |
| `configs/`、来源目录内的部署配置，例如 `policy.yaml`、`model.json`、`providers/*.yaml`、`devices/*.yaml` | 继续忽略，提交对应的 `*.example` 模板 |

源码目录内的 env、缓存、构建产物和运行目录仍被忽略。把本机配置放在部署配置位置，不要放入源码目录；源码目录中的 JSON/YAML 会作为代码资产被 Git 发现。

现场专用 Compose 覆盖文件使用 `compose.<名称>.local.yaml` 或 `.yml`，例如 `compose.lift2.local.yaml`；`compose.local.yaml/yml` 和 `compose.override.yaml/yml` 也被忽略。可显式传给 `./scripts/up.sh compose.lift2.yaml compose.lift2.local.yaml`。普通命名的 `compose.<名称>.yaml/yml` 留给共享文件。

仅本机需要的额外忽略项写入 `.git/info/exclude`，避免修改共享 `.gitignore`。忽略规则不会停止跟踪已经提交的文件，也不会自动解决已跟踪文件的本地修改冲突；这类改动仍需先保留并合并。

## Compose 快捷入口

完成 setup 后，`up.sh` 会先停止并清理当前部署。清理成功后，脚本使用同一组 Compose 文件执行 `up -d`。基础文件 `compose.yaml` 自动加入，覆盖文件按传入顺序追加。无参数时只启动基础服务。

```bash
./scripts/up.sh
./scripts/up.sh compose.acone.yaml compose.webui.yaml
./scripts/attach.sh
./scripts/down.sh

./scripts/build.sh rc
./scripts/build.sh ipc-anchor
./scripts/build.sh webui
./scripts/build.sh example
./scripts/build.sh connector:mock
./scripts/build.sh connector:acone
```

build 按单个目标查找 Compose 构建声明。裸目录名表示 policy 来源，connector 必须写 `connector:<来源>`；不会因为名称相同而混用。build 只构建镜像，不启动目标。down 继续使用项目统一退出和资源回收流程；需要额外 Compose 参数时使用 `scripts/compose.sh`。

## YAML 主配置与手动迁移

RC 主配置使用 `rc.yaml` 或 `configs/rc.<profile>.yaml`，策略和原生链固定使用 `policy/<id>/policy.yaml`；模板对应 `.yaml.example`。RC 显式路径也接受 `.yml`：已有唯一 `.yml` 时原地使用，同名 `.yaml/.yml` 并存时报错。每个 LLM 策略目录中的 `provider.yaml` 和 `providers/*.yaml` 由 setup 从同名 `.example` 首次生成，权限为 `0600`。再次运行 setup 会保留已有文件。凭证填写在所选供应商文件中。llm_failure 的任务和提示词按供应商填写。旧 Decisions 题型须手工更新，清单中的旧任务与提示再按[失败检测策略的升级步骤](../policy/llm_failure/README.md#升级与切换)迁入 provider。llm_direction 的任务仍在策略主配置中。

`model.json`、checkpoint 元数据、机器运行记录、状态快照、`global.env` 和部署 env 保持原格式。

旧主配置 JSON 必须手动迁移。先正常 `down`，再将原值填写到新 YAML（JSON 内容本身也是合法 YAML，可先手动改扩展名），并将旧主配置移出活动配置位置。setup 检测到旧文件或新旧并存时会报错，不会自动转换，也不会为它另建默认 YAML。实施更新不会改动本机已有配置。迁移后执行 setup 重建 RC 依赖镜像一次，再按原覆盖参数启动；两个 LLM 策略也需用 `./setup.sh --policies llm_failure,llm_direction` 构建带 YAML 解析依赖的运行镜像。

YAML 使用 1.2 语义，数据仍限于字符串、有限数字、布尔值、null、列表和字符串键字典。重复键、多文档、YAML 1.1 指令、自定义标签、合并键和循环引用均拒绝；日期文本需加引号。普通别名按独立值进入运行时。错误只给出文件、位置与类别，不打印配置原文。

`config rc save`、`policy <实例> config save` 和 `policy manage save`保留未改动节点的注释、键顺序、引号及多行文本样式；列表评论按值及出现次序匹配。setup 只补缺失默认键，保留当前列表和显式 null；运行时保存完整有效快照。保存前重新解析输出并严格校验类型，再逐文件原子替换。RC 草稿和全局字段采用 JSON；策略 config set 的值保留原文，由 configure 解析。宿主 `compose.sh down` 无需 YAML 库，也不会触发依赖安装。

## 依赖镜像与只读源码

默认部署将项目源码只读挂载到依赖镜像。RC、SDK、策略实现、Qwen vendor 及其补丁、启动和 anchor 脚本、Python 仿真程序和测试代码均从宿主读取。RC 镜像在安装锁定依赖后对 Textual 8.2.8 的 `Strip.divide` 应用全宽分割修复，构建时校验 Textual 版本和文件修改前后的 SHA256。

RC 从 `/workspace/src` 导入，SDK 从 `/workspace/packages/policy-sdk/src` 导入。模型实现路径由各策略 Compose 声明，只有 Qwen 的 PYTHONPATH 包含 vendor；Pi05 使用镜像内锁定的官方 LeRobot。启动会验证声明的模块来源；目录缺失、不可读、来源错误都失败，不回退到旧安装包。所有源码 bind 都是只读且 `create_host_path: false`。字节码缓存统一写入容器 `/tmp/rc-pycache`，不会读取或写入宿主源码目录里的缓存。

| 修改内容 | 生效操作 |
| --- | --- |
| RC、SDK、基础 entrypoint 或 anchor | 正常 `down` 后重新 `up -d --no-build`，连同策略运行组一起重新创建 |
| RC 的 Textual 依赖补丁 | `./scripts/build.sh rc` 构建镜像，下次重新创建 RC 时生效 |
| 策略 main.py 或实现包 | `policy switch <当前策略>`；在链中则 `policy switch <当前链>` |
| Qwen vendor 或 Transformers 补丁 | 重新 switch，创建新的策略容器 |
| Python ROS 仿真程序 | 重新创建 ros-sim 容器 |
| 第三方依赖、Python/CUDA/系统环境 | 修改对应依赖声明并重建相关镜像 |
| connector 实现 | 通过命名 profile 执行 `connector switch <名称>`，或正常 down/up 重新创建连接 |
| ROS 消息定义 | 重建 ACOne connector 镜像，重新编译消息包 |

首次迁移需要一次完整构建：先用原部署的 `./scripts/compose.sh down` 正常收尾，再更新源码、执行 `./setup.sh --policies <需要的策略>` 和 `./scripts/compose.sh build ipc-anchor robot-control`，最后使用原有 Compose 覆盖参数 `up -d --no-build`。两个 Qwen 仍按相同构建输入去重。以后普通源码修改无需 setup/build。迁移前的旧镜像仍含旧实现，不能作为“源码已外置”的验收镜像。

不会监视文件或主动替换已导入模块；运行中编辑源码不保证立即生效。整组切换先证明完整旧组退出，实例冷重载按目标实例取得退出证明。

## 基础设施元数据

setup 记录 `.setup/runtime.json` 和 `.setup/base.env`：部署 UUID、基础 project、rpc 卷、宿主根目录到 `/workspace` 的映射、UID/GID、实际 Docker Unix socket/GID。复制到新项目路径后重新 setup 会得到新的部署身份。不要手工复用另一部署的运行账本。

RC 镜像固定 Docker CLI 28.5.1 与 Compose 2.39.1。宿主使用支持 additional_contexts、JSON config 和 external volume 的 Compose；本轮宿主验证版本见 verification.md。

RC 读取 `/workspace/policy/<id>/compose.yaml`，但 bind source 必须是 daemon 宿主路径。管理器把相对策略目录的 bind 路径转换为宿主绝对路径。`deployment.env` 的 Compose 插值属于该策略；父进程的模型变量不会覆盖它。通用预定义变量包括 `RC_HOST_PROJECT_ROOT`、`RC_HOST_POLICY_DIR`、`RC_UID`、`RC_GID`、`RC_IPC_ANCHOR_ID`、`RC_RPC_VOLUME`。

本版仅支持本地 Unix Docker endpoint，不支持远端 daemon 路径映射。Docker socket 给予 RC 实际容器管理能力；read-only 挂载标记不能使 Docker API 只读。策略本身不挂载该 socket。

## 启动、切换、恢复

```bash
./scripts/compose.sh up -d --no-build
./scripts/compose.sh attach robot-control
./scripts/compose.sh down
```

基础仅两个容器。anchor 初始化通信卷并永久降权，healthcheck 检查 PID 1 的实际 UID。RC 和策略加入同一个 anchor 的实际 container ID 对应的 IPC namespace。

`startup_policy=null` 时保持空策略。指定默认策略时，RC 先取得部署锁、核对残留容器和外部 reader，再创建默认策略并初始化。成功后暂停。整组切换销毁完整旧组后再启动新组。实例冷重载仅替换目标，清理按容器 ID 和所属代次的标签进行。

策略或 connector 引用外部 Docker 网络时，RC 在切换预检和登记创建意图前检查 Compose 解析出的实际网络名。预检报 `network … not found` 时，核对模型服务所在网络及策略的 `deployment.env`，修正后可直接重试。Compose 失败时，操作员事件和 RC 日志直接输出原始 stderr，录制期间也写入会话事件日志。

`outputs/runtime` 保存创建意图、CID、代次、退出记录与图像池身份；`outputs/recovery` 保存外部模型 owner/instance/图像 reader。账本是恢复依据，清理完成前不要删除。恢复时先取得本地与全部外部读者退出证明，再在相同 anchor/IPC 代次中核验图像头并回收旧段；IPC 身份不符时保留记录，交给完整 namespace 收尾。Docker create 超时且始终查不到容器时，不能证明请求没有迟到，保留意图并停在 BLOCKED_CLEANUP。新记录会保存可取得的首次创建错误，再次核对时随实例和项目名一起显示。恢复 daemon 后重新执行 down；仍无法确认时需要人工核查 daemon 的实际结果，不能靠删除账本绕过。

anchor 被替换或在同一 CID 中重启时，RC 不能原地迁移 IPC namespace；管理器同时核对 CID 与启动代次。它停止旧策略并进入 BLOCKED_INFRA；宿主完成 down 后一起重建 RC 与 anchor。外部读者未释放时 down 会报错并保留基础设施。

RC 的 `timeouts.shutdown_s` 默认 115 秒，基础 stop_grace_period 为 125 秒。退出请求到达时即建立唯一绝对期限，正在执行的 Docker CLI 可取消，失败收尾不重新获得完整预算；需要更长预算时同时调整两者。强制清理即使获得退出证明也保留非零退出事实；宿主 down 会读取 RC 的实际 ExitCode。无法取得证明时 RC 有界退出并保留账本、未知 reader 的图像；down 继续收尾失败则保留 anchor。

## 从旧配置切换

本版不提供 v2 运行兼容。先用旧版本自己的完整部署入口完成旧容器与外部资源收尾，再使用本版。

删除 RC 的 `policy_hosts`、policy 的 `policy_host`/`deployment`，将 schema 改为 3；旧 GPU/cache/model mount 取值写入各策略 `deployment.env`。Qwen `params.model_config_path` 改为相对策略目录的 `model.json`；外部权重仍可共用宿主目录。目录必须符合新 ID 规则，不自动重命名用户目录。根级策略 overlays、`rpc-init` 与 `--no-reset` 均已删除。

## 从 RC/SDK 0.11 迁移重载命令

RC 与 SDK 一起升级到 0.12，策略清单仍为 schema 3。旧清单中的 `effect: reload_policy` 现在只替换命令目标实例。需要原先整链重建行为的自定义命令，在其来源策略清单中改用 `effect: reload_all_policy`。重试统一使用 `policy <实例> retry`，固定命令树关键字禁止注册为自定义命令。setup 保留已有本地配置，请按需同步模板。初始化和 ready 握手双向协商 `tui_command_effects_v2`，使用重载 effect 的策略在版本不匹配时会报告升级错误。

## 从 0.12 升级到 0.13

需要在原进程重新初始化的命令可在 schema 3 清单中声明 `effect: reinitialize_policy`。同时更新 RC、策略 SDK 和 host，显式切换一次以启动新 host。RC 在 host 握手中检查此操作和期限支持，RC 与 SDK 在 `tui_command_effects_v2` 中双向协商。只声明旧 effect 的清单沿用已有握手。已有 `switch-model` 和 `switch-provider` 继续冷重建命令目标实例。

旧 RC 配置省略 `logging.level` 时采用 INFO。需要保留每次动作请求的普通文本记录时，在 RC YAML 设为 TRACE 后重启 RC。任务级的供应商失败记录及显式命令回执使用各自的记录通道。


## 从 0.13 升级到 0.14

RC 和 SDK 同步升级到 0.14，主配置保持 schema 3。命令按 [统一命令树](commands.md) 迁移，旧文本语法不再作为执行别名；HTTP MCP 原有结构化工具名保留，并新增 `policy_config`。`resume` 不再代替 MCP 归还，使用 `mcp return`。

内置策略均提供 `configure(context, config, key, value, callback)`；外部策略未实现时仍可运行，但新的配置设置入口会明确拒绝。设置项和值由策略解析，普通修改保持受管配置引用，reset/reinitialize 回调在函数返回后执行。新接口通过独立 capability 握手；更新 RC/SDK 后完整重建运行组，避免沿用已导入旧 SDK 的执行进程。仅本次 Python 源码和接口变更无需重建第三方依赖镜像。

`config rc set` 只编辑草稿，`config rc save` 落盘后重启生效；退出会丢弃未保存草稿。实例配置保存只使用已确认快照，失败候选不写入来源文件。

## 从 0.14 升级到 0.15

RC 与 SDK 同步升级到 0.15.0，清单仍为 schema 3。更新源码后完整重建运行组以加载新 host；本次没有新增第三方依赖。旧 `args: [str, int]` 继续执行，新增对象参数和 `config_hints` 可按 [策略编写说明](policy-authoring.md#参数提示与路径补全015) 逐步添加。setup 保留已有本地 YAML，不自动覆盖用户声明；九个内置来源的示例清单已补齐提示。

本地 TUI 增加跨重启历史虚影、显式确认的 Tab 菜单及非阻塞格式提示，按键说明见 [输入辅助](commands.md#输入辅助rcsdk-015)。HTTP 能力查询增加参数提示元数据，原结构化命令的基础参数类型及执行约束不变。历史按配置文件隔离保存在 outputs 下，不进入来源清单或模型配置。

## RC 与 SDK 0.17

RC 与 SDK 同步使用 0.17.0，schema 保持 3。RC 镜像不包含 ROS，独立 connector 提供设备连接；`./setup.sh --policies example --connectors mock,acone` 准备所需镜像，setup 不覆盖本地设备 YAML。连接使用 [connector 配置](connectors.md)，命名 profile 为 `{connector: body, source: acone, config: devices/robot-main.yaml}`，设备参数与 `ros_domain_id` 位于 connector 来源目录。

`connector switch` 重建 connector 并清除各 policy 实例的旧设备状态。模型保持加载，切换完成后暂停，跨机型时由用户手动选择策略。逐实例冷重试与录制分会话见 [热切换说明](connector-switching.md)。

已有 schema 3 策略配置可直接加载。setup 合并配置时会移除旧的 `execution.on_connector_switch` 字段及其白名单和补全提示。
