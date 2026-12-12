# WebUI 监控与位姿曲线

可选 Vue 静态前端，由独立 Nginx 容器提供。RC 负责三路 MJPEG 和现有 MCP；`llm=true` 时浏览器请求同源 `/ai/chat/completions`，Nginx 使用服务端配置访问 OpenAI 兼容 Chat Completions API；`llm=false` 时按行提交 TUI 文本命令批次。上游不需要支持 CORS。生产环境没有新增 Python/Node 业务后端，不读取 policy 共享内存，也不挂载 Docker socket。

## 准备与启动

先按项目流程准备 RC、anchor 和所需策略镜像。本次动态 MCP 助手需要同步更新 RC 与 WebUI。先用原部署的全部覆盖参数执行统一 down，确认旧运行组清理完成，再按项目流程更新源码／镜像并启动。旧 RC 缺少工具代次保护时，网页会提示升级，不降级为无保护写入。该 WebUI 升级不额外改动当前 SDK / Policy 契约（Policy API v2 见 [策略作者规范](policy-authoring.md)）。

```sh
# 只创建缺失的本地配置
test -f webui/config.json || install -m 600 webui/config.json.example webui/config.json
chmod 600 webui/config.json
./scripts/compose.sh -f compose.webui.yaml build webui
./scripts/compose.sh -f compose.webui.yaml up -d

# 保留同一 overlay，走项目统一清理
./scripts/compose.sh -f compose.webui.yaml down
```

默认地址为 `http://127.0.0.1:8080/monitor`；`RC_WEBUI_PORT` 可改宿主端口。基础 compose.yaml 仍只有 RC 与 ipc-anchor，overlay 添加 WebUI。该容器使用宿主 UID/GID、只读根文件系统及临时 `/tmp`。

### 监控工作区

顶部可切换监控、关节位姿和末端位姿，访问暂停／恢复、复位、AI 日志导出、操作历史和主题。监控标题下方显示运行状态、当前策略、控制权、动作队列和 RC 录制。点击这行信息或左上角的连接状态，查看运行 ID、配置版本、连接器、已消费目标、录制样本以及各相机帧率和帧龄。窄屏下部分指标只在详情中显示。查看详情无需接管。

- 标题右侧的布局按钮可切换视图。**并排**按左腕、头部、右腕排列。**主次**默认放大头部，点击其他视角的图钉可切换主画面。窄屏下画面换行，主体独立滚动。点击画面进入单图页 `/monitor/left_wrist`、`/monitor/head` 或 `/monitor/right_wrist`，可直接切换相机，点返回箭头回到总览。
- **辅助线**叠加九宫格。画面下方依次显示相机名称、传输参数、本页视频时长和操作图标。相机名旁的绿点表示实时画面。每路相机下方的相机图标将当前预览帧以 640×480 PNG 保存到本机。辅助线和界面标签不写入图片或视频。未收到图像、断流或画面过期时禁用快照，已有画面会标明“最后画面”。这些操作不会调用模型或改变 RC 录制。
- **沉浸监控**。点击右上角的沉浸图标，或在输入框外按 `F`，将监控扩展到整个网页。桌面默认左侧主画面、右侧两路辅助画面，竖屏时主画面在上。可切换并排、主次或单图，退出后恢复普通模式的布局选择。鼠标悬停或键盘聚焦可显示单路操作，触屏上点画面右上角的省略号。标题栏仍可查看连接与运行状态、使用暂停／恢复。点击退出图标、按 `F` 或 `Esc` 返回。进入、退出和换主画面都不会提交命令。
- **界面动效**。布局变更、切换主画面和相机放大使用短暂的位置、缩放过渡，运行详情、历史和指令面板打开时轻微淡入。开启系统的“减少动态效果”后直接切换。构图、缩放和界面动画均不写入下载内容。

### 指令面板和草稿

点击输入框左侧图标，或按 macOS 的 `⌘ K`、其他平台的 `Ctrl K`，打开指令面板。沉浸时可点顶部波形图标。搜索框支持按名称筛选快捷查询与页面，按上下键选中，按 Enter 确认。也可直接点选。选择页面仅在网页内导航。选择已有查询或“使用原文”会回到输入框，编辑完毕后还需要手动发送。直接模式的预设查询只填入只读 TUI 命令。面板显示“替换草稿”时，确认后会覆盖原草稿。若想保留原文，可选择“继续编辑草稿”或用 Esc 退出面板。

在输入区外按 `/` 可直接聚焦输入框，切页和收起都保留草稿。按 Enter 或点击发送才提交，Shift + Enter 换行。“清空”可丢弃草稿。文字模式识别到明确看图请求时，发送前提示预计提供给模型的视角，编辑草稿不会请求快照。通话、听写、执行或等待结果核对期间保留原有操作入口，暂不打开指令面板。沉浸时按 Esc 先关闭当前面板或收起草稿，再按一次退出沉浸。Esc 不取消已提交的操作。

### 语音转文字

点击发送键左侧的话筒“语音转文字”并允许使用麦克风。默认听写普通话，识别文字显示在光标位置，选中文字时会替换选区。点击“结束听写”后可以核对、修改，再按 Enter 或点击发送。文字助手模式按自然语言指令处理，人工命令模式按输入框中的 TUI 命令逐行提交。

听写可独立于实时通话使用，无需模型 API 密钥。识别由浏览器的 Web Speech API 提供，部分浏览器会将音频发送给浏览器厂商的识别服务，实际可用性取决于浏览器、网络和麦克风权限。听写与实时通话共用麦克风，两者一次使用一个。[浏览器语音识别说明](https://developer.mozilla.org/en-US/docs/Web/API/SpeechRecognition)

### Sage 实时语音与预设音色

Sage 提供两种实时通话。GPT-Live 使用 `gpt-live-1.1` 对话，将后台任务委托给 `gpt-6-luna`。Gemini 使用 `gemini-4-live` 对话，将后台任务委托给 `gemini-4-neon`。两者都能边通话边查询或执行，使用当前 RC 发布的结构化 MCP 工具。已受理的操作可在顶部“操作历史”中查看。

在部署机私有的 `webui/config.json` 中配置文字助手和可用的通话服务。下面的组合使用 Neon 处理文字，并允许操作者在拨号前选择 GPT 或 Gemini。

```json
{
  "provider": "gemini",
  "model": "gemini-4-neon",
  "gemini_api_key": "<Gemini API Key>",
  "openai_api_key": "<OpenAI API Key>",
  "live": ["openai", "gemini"],
  "timeout_s": 60
}
```

| 使用方式 | 私有配置中的 `live` | `webui/config.json` 中的通话密钥 |
| --- | --- | --- |
| 仅 GPT-Live 通话 | `true` 或 `["openai"]` | `openai_api_key` |
| 仅 Gemini 通话 | `["gemini"]` | `gemini_api_key` |
| 两种通话都启用 | `["openai", "gemini"]` | 分别填写两家的密钥 |
| 关闭通话 | `false` 或省略 | 可留空 |

同一家提供文字和通话时，设置 `provider` 为 `openai` 或 `gemini` 并只填写 `api_key` 即可。需要区分同一家服务的文字和通话用量时，将文字密钥填入 `api_key`，通话密钥填入对应的 `openai_api_key` 或 `gemini_api_key`。使用两家服务时分别填写对应字段。浏览器的模型列表仅显示已启用且具有密钥的通话服务。

使用旧版环境变量的部署，请将 `OPENAI_API_KEY` 和 `GEMINI_API_KEY` 的值分别迁至私有文件的 `openai_api_key` 和 `gemini_api_key`。Vite 和 Compose 都从该文件读取模型密钥。按原部署参数重建并重新创建 WebUI 容器后刷新网页。只使用通话和人工命令时可设置 `"llm": false`。选择 DeepSeek 时，电话按钮、音色设置和两家的通话接口均关闭；麦克风听写仍可使用。

打开电话按钮旁的**通话设置**，选择模型和预设音色，再拨号。GPT 提供 38 种预设，初始为 `marin`。Gemini 初始为 `Kore`，支持按名称搜索，从 Google 分页加载扩展预设目录；目录暂时不可用时仍可选择内置音色。浏览器分别记住两种服务的音色，挂断后可为下一通电话更换。[GPT-Live 音色](https://developers.openai.com/api/reference/resources/live/methods/create/) · [Gemini Live 音色](https://aistudio.google.com/docs/live-api/capabilities#change-voice-and-language)

通过 localhost 或 HTTPS 访问并允许麦克风。GPT 通过 WebRTC 收发音频。Gemini 由 WebUI 服务端签发限定模型、音色及工具的单次短期令牌，浏览器通过 WebSocket 收发音频；Neon 请求经同源代理发送。长期密钥保存在服务端。通话中输入框显示本地麦克风波形，挂断后恢复草稿。[GPT-Live WebRTC](https://developers.openai.com/api/docs/guides/voice-webrtc?api=live) · [Gemini 短期令牌](https://aistudio.google.com/docs/live-api/ephemeral-tokens)

可问“这个工程里 RC、connector 和 policy 怎么分工？”或“现在用的连接器和策略是什么？”。每次新建通话时，语音模型和委托模型都会收到相同的工程背景。涉及当前部署时，助手通过 `robot_status` 查询控制频率、连接配置来源及连接状态、控制权、已安装策略和已加载实例的用途。连接配置来源不能证明已经在真机上执行任务。

也可说“把当前策略的任务改成用左手拿起红色杯子”。Live 用中文交流，查询当前实例后，把任务翻译成英文，如 `Pick up the red cup with the left hand.`，再提交给该实例已注册的 `switch-task`。有多个可用实例且目标含糊时，助手应先询问。修改成功后仍由 MCP 持有控制权并保持暂停，网页显示实际提交的英文任务。已受理操作以 RC 回执为准。对其他操作，语音后台使用 `mcp_catalog` 发现工具和参数，再用 `mcp_call` 逐条调用。WebUI 在执行前复核实例、参数和控制代次。

**按需看图。** 可以说或输入“看看头部相机画面”“看看左腕和右腕相机画面”或“看看三路相机画面”。明确看图但未点名视角时使用头部。文字助手将 MCP 的单次 `state` 快照作为带相机名的 `image_url` 发给当前配置的视觉模型；语音会话的 `camera_snapshot` 只接受当次用户语音指明的视角，将 JPEG 交给委托模型。普通状态查询和运动默认只传结构化数据。GPT 语音图片按 WebRTC 的消息大小上限缩放，Gemini 将授权快照随 Neon 请求发送，日志只记录看图操作的元数据。

点击右上角的时钟箭头打开**操作历史**，查看本页文字和语音 Agent 的工具操作。每项列出来源、时间、工具、目标、状态和可用的操作 ID。数字表示进行中的操作。按工具名、实例或回执 ID 搜索，或选择“进行中”“需关注”筛选。搜索仅在本页进行，不会重发命令。按 Esc 或点击面板外部可收起，收起期间仍会更新。本页保留进行中、待确认的操作和最近 100 个已结束操作，刷新清空。

语音助手发起委托后可以继续交谈。独立写操作收到 RC 的操作 ID 后即向通话返回受理状态，并在后台跟踪回执。可以问“刚才的任务好了吗”，也可以继续做只读查询。通话还在进行时，终态会作为简短语音更新发送给 Sage。涉及多步控制时，后台按顺序等待前置操作成功并复核控制代次；有写操作在途时，后来的冲突写入会被拒绝。挂断后，只要本页仍打开，已受理的操作仍会更新到操作历史。断线且无法确认结果时保留待确认状态，不会自动重发。

通话中或挂断后，点击顶部“导出 AI 运行日志”即可下载当前页面的 JSON，刷新或关闭页面前请先导出。按 `liveCallId` 找到本页的第几通电话，按 `sequence` 和 `timestamp` 查看顺序：

| 事件 | 含义 |
| --- | --- |
| `live.handshake`、`live.call.connected` | 建立会话的 HTTP 状态、收到通话接通事件 |
| `live.input_transcript.delta` | 服务返回了一段用户语音的转写 |
| `live.output_transcript.delta` | 服务返回了一段模型回复的转写 |
| `live.delegation.created`、`live.delegation.response.started` | 模型发起后台委托、委托模型开始一轮处理 |
| `live.tool.called`、`live.tool.finished` | WebUI 调用的语音工具及其执行状态 |
| `live.work.accepted`、`live.work.finished` | 语音工具提前返回已受理，以及后台跟踪结束时的状态 |
| `live.rc.result`、`live.rc.receipt` | 只读状态查询返回结果，或 RC 返回 `take`、`policy_command` 的操作回执状态 |

`live.call.ended` 记录结束原因。两种转写事件只标记收到片段的时间，可以用来区分“用户语音已有转写”“模型已经回复”“进入了工具委托”。语音诊断仅记录元数据，不包含原始音频、转写正文、任务参数或工具结果正文。左侧话筒的浏览器听写独立于电话通话。

### 浅色与深色主题

顶部右侧的月亮／太阳按钮在当前浅色主题与深色主题之间即时切换，支持键盘操作。首次打开默认浅色，之后在当前浏览器中记住选择；切换页面、刷新和同源的其他标签页保持一致。浏览器禁止偏好存储时仍可切换，但刷新后恢复默认。

深色主题覆盖相机监控、关节与末端位姿、输入框、AI 日志和回执。图表坐标轴、曲线及灰色参考线同步换色，相机图像与导出的视频保持原始颜色。切换只改变外观，不重新连接数据源、不清空历史或录像，也不取消执行中的请求。

主题配色集中在前端 `src/theme.css`。本次主题升级只需更新 WebUI，无需更新 RC 或 policy。

### 关节位姿与末端位姿

“关节位姿”（`/joints`）和“末端位姿”（`/eef`）展示机器人实际反馈。默认展示双臂，可只看左臂或右臂。每臂 7 张图，关节为 J1～J6 与夹爪，末端为 X/Y/Z、Roll/Pitch/Yaw 与夹爪。回看时卡片读数仍表示最新有效反馈。

点击**设为参考**可在本页同时记录双臂的关节和末端反馈。切换页面后仍可比较，图中虚线标记参考值，Δ 为最新值减参考值，角度直接相减。点击“清除参考”取消。反馈中断、RC 运行 ID 或连接器代次变化后，参考自动清除。浏览器只保留一个参考样本，不会向设备下发目标。

**导出 CSV**保存所选页面与手臂的最新一组有效数值、单位、参考值及差值。无参考时相应字段留空。时间按浏览器首次接收时刻对齐状态流采样时间，以 UTC 写入。回看曲线不改变导出时点。反馈不可用时保留最后读数，禁用设为参考和导出。

每图横轴固定为 60 秒。首次反馈从左端开始绘制，画满后最新点留在右端、旧数据移出视窗；**移出视窗的数据仍保留**。在图内向上滚轮回看、向下滚轮向最新时间移动；离开最新位置后时间窗口固定，回到最新位置自动继续跟随。“回到实时”按钮或 End 键也恢复跟随，左右方向键移动 5 秒，Home 回到最早数据。每图独立保存位置，切换页面不丢失。

纵轴暂时固定：关节角与 RPY 为 ±π rad，XYZ 为 ±1 m，夹爪为 −6～1 原始单位；当前值超范围时显示提示，曲线按边界裁剪。范围集中定义在前端 `src/lib/pose/window.ts`。没有反馈时显示等待，反馈过期或断流时标明状态和最后有效值；不跨缺失区间连接曲线，不用旧值补造样本。

打开 WebUI 即以一条应用级状态流同时记录两种位姿，即使停留在相机页也继续采集。Worker 在内存中分块保留本次网页会话收到的全部样本，只提取可见窗口绘图；切页保留，刷新或关闭清空，不恢复过去的网页会话。历史内存随会话时长增长。后台尽力接收，浏览器挂起或网络断开期间不保证采集，恢复后显示断点。RC 重启后继续保留本次网页历史，但新旧运行之间断开曲线。

支持 Web Locks 与 BroadcastChannel 的浏览器会在同源网页之间共用三路相机及一路状态的网络接收，避免多个页面耗尽 HTTP/1 连接名额。每页的位姿历史、视频编码和录像缓存仍独立；接收者关闭后由其他页面接替。每个接收者只有一包在途，慢页面跳过旧包，不拖慢其他页面。不支持这些能力时使用各页独立连接，多页面并用受浏览器连接数限制。

RC 新增只读 `GET /state/stream`（SSE），每条 `data` JSON 包含 `run_id`、`sequence`、`sampled_monotonic`、`state` 和 `error`。有效 `state` 包含 `qpos`/`eef`（各 14 值，左臂 7 值在前）、`sequences`、`timestamps`、`feedback_age_s`；反馈不可用时 `state=null` 并附错误。独立采样器目标 50 Hz，多个订阅共享一次读取与序列化，无订阅时停止；慢客户端跳过旧包，前端按流序号记录缺口。50 Hz 是状态快照频率，不会提高传感器自身的新反馈频率。

该接口沿用 MCP token 保护和同源代理，访问无需接管，不改变运动、控制权、录制或 policy 等待任务；原 MCP `state` 快照工具和 policy/SDK 契约保持兼容。本次升级需要同步更新 RC 与 WebUI；保留原部署所有 Compose 覆盖参数，先走统一 down 清理，再按原流程构建和启动。旧 RC 无状态流时，位姿页会提示确认 RC 支持，其他页面仍可用。

### 浏览器视频导出

网页自动将每路收到的预览图像累计成独立录像，无需点击开始，也不调用 RC 的 `record` 工具。每幅图像底部的下载图标可导出该路从本次网页首帧到点击时刻的视频；导出期间继续录像，重复导出仍包含本次完整历史。尚未收到并保存图像时按钮禁用。

下载文件为 **640×480、固定 30 fps、无音轨的 VP8/WebM**，可在支持 WebM 的浏览器或播放器中播放和拖动定位。画面缺帧或连接中断时使用最后收到的帧填充时间轴；后台标签页仍尝试接收图像，浏览器暂时挂起时在恢复后补齐旧帧，不用恢复后的新画面倒填过去。页面后台运行不保证能收到相机的每一张原始图像。

三路接收和录像由页面级 Worker 管理，切换到单图页不停止另外两路；页面展示使用同一图像来源，不再额外订阅 MJPEG。编码后的数据暂存于浏览器 IndexedDB，按页面会话隔离；刷新或重新打开网页开始新记录，之前的会话不提供历史导出入口。页面正常离开时释放订阅，新会话清理无活跃持有者的旧缓存，不删除其他打开页面的缓存。

录像优先支持桌面 Chrome／Edge，通过 `localhost`、`127.0.0.1` 或 HTTPS 访问。缺少所需编码能力时仍显示监控，并提示录像不可用。浏览器存储耗尽、编码器失败或处理长期积压时停止该路录像累计并明确提示；已保存部分可继续导出，文件名包含 `partial`。视频导出失败可以重试，不清空原始记录。长时间录像需要足够的浏览器存储空间。

日志、单图路由和视频导出升级只涉及 WebUI。保留原部署的全部 Compose 覆盖参数，重建并重新创建 WebUI 容器后刷新页面即可；无需修改 RC／policy 配置或增加服务端录像进程。

## 与真机、TUI 同时使用

适用于本地 Linux Docker 部署。先准备 RC、anchor、所需策略及 WebUI 镜像；厂商机械臂和相机驱动由现场独立启动，ROS 域、话题和 safety 沿用已验证的真机配置。切换运行方式或修改 RC 监听地址前，先用**原部署的全部覆盖参数**执行 `./scripts/compose.sh ... down`，等待统一清理完成。

ACOne 的 ROS 连接已经移入独立 connector，只有该容器使用宿主机网络。RC 和 WebUI 使用基础 Docker 网络，真机与 mock 都使用默认上游 `http://robot-control:4000`。`compose.acone.yaml` 已将容器内 MCP 监听设为 `0.0.0.0:4000`；宿主端口仍由基础 Compose 的 `RC_MCP_PORT` 映射到 loopback。若配置了 `ROBOT_CONTROL_MCP_TOKEN`，RC 和 WebUI 保持相同值，代理会添加它。

从旧部署迁移时，移除终端或 `.env` 中的 `RC_WEBUI_UPSTREAM=...host.docker.internal...`。这个覆盖仍可用于操作者单独部署在宿主机的 RC，但不再用于本项目的 ACOne Compose 组合。上游变量独立于下文 AI 的 `endpoint`，不会进入浏览器公共配置。

在已准备好 `webui/config.json` 的项目根目录中执行；ROS 域和话题在 `connector/acone/devices/robot-main.yaml` 中使用现场值：

```sh
unset RC_WEBUI_UPSTREAM
./setup.sh --policies example --connectors acone
./scripts/compose.sh -f compose.acone.yaml -f compose.webui.yaml build webui
./scripts/compose.sh -f compose.acone.yaml -f compose.webui.yaml up -d --no-build
./scripts/compose.sh -f compose.acone.yaml -f compose.webui.yaml attach robot-control

# 停止时保留同一组覆盖文件，走项目统一清理
./scripts/compose.sh -f compose.acone.yaml -f compose.webui.yaml down
```

浏览器访问 `http://127.0.0.1:8080/monitor`。WebUI 仍只发布到宿主机本地地址；从其他电脑访问可使用 `ssh -N -L 8080:127.0.0.1:8080 用户@机器人主机`，再打开本机同一网址。TUI 和网页连接同一个 RC，控制权与文本批次打断规则不变。TUI 的 `exit` 或退出快捷键会关闭 RC，网页随后失去后端连接。

现场先检查连接状态及三路画面，再测试需要的控制操作。切回 mock 前先按上述组合 down，再按普通 WebUI 流程启动。仅 WebUI 代码变化需要重建 WebUI；此次 connector 迁移则需要同时更新 RC、anchor 和 connector 镜像。

## API 配置

### OpenAI 官方文字模型

在服务端私有文件 `webui/config.json` 选择 `openai`，并填写 API 项目有权使用的模型。例如，下面的配置使用支持文字、图片输入和流式回复的 GPT-5.4 mini。[模型说明](https://developers.openai.com/api/docs/models/gpt-5.4-mini)

```json
{
  "llm": true,
  "provider": "openai",
  "model": "gpt-5.4-mini",
  "api_key": "<OpenAI API Key>"
}
```

文字助手使用私有文件中的 `api_key`，留空时使用 `openai_api_key`。请求发往官方 Chat Completions 地址，`endpoint` 可省略。缺少密钥或模型时，文字发送不可用。[Chat Completions 接口](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create)

### Gemini 官方文字模型

将 `provider` 设为 `"gemini"`，省略 `model` 即使用 `gemini-4-neon`。文字助手优先读取私有文件中的 `api_key`，留空时使用 `gemini_api_key`。Neon 支持 `low`、`medium`、`high` 和 `xhigh` 四档推理强度，省略 `effort` 使用模型默认值。[Gemini 4 Neon](https://aistudio.google.com/docs/models/gemini-4-neon) · [Google 兼容接口](https://aistudio.google.com/docs/openai)

### DeepSeek 与其他兼容服务

选择 `"provider": "deepseek"` 后，WebUI 使用文字助手并关闭实时通话，即使配置中仍有 `live` 和其他供应商的密钥。DeepSeek 默认使用官方 Chat Completions 地址，也可填写自建网关的完整 `endpoint`。[DeepSeek API](https://api-docs.deepseek.com/)

```json
{
  "provider": "deepseek",
  "model": "deepseek-flash",
  "api_key": "<DeepSeek API Key>"
}
```

旧配置省略 `provider` 或使用 `"compatible"` 时，WebUI 可通过 `api.deepseek.com` 主机名或标准 DeepSeek 模型名识别并关闭通话。自建网关同时使用自定义域名与模型别名时，请显式设置 `"provider": "deepseek"`。

其他兼容服务继续使用 `endpoint` 和 `api_key` 配置文字请求。

```json
{
  "llm": true,
  "endpoint": "http://host.docker.internal:8000/v1/chat/completions",
  "model": "your-model",
  "api_key": "",
  "timeout_s": 30,
  "effort": null
}
```

`endpoint` 是完整 HTTP(S) 请求地址，不自动追加路径，允许路径前缀和查询参数，不允许用户名、密码、fragment、控制字符或反斜线。非 ASCII 路径/参数使用 URL 百分号编码；Nginx 代理会把其中的字面 `$` 编码为 `%24`，避免变量展开。`localhost` 现在指 **WebUI 容器自身**；宿主服务使用已配置的 `host.docker.internal`，远端服务填写容器可达地址。`timeout_s` 大于 0 且不超过 120，限制每一次模型调用。`effort` 缺省或为 `null` 时不发送推理强度参数；可选 `none`、`minimal`、`low`、`medium`、`high`、`xhigh`、`max`，逐轮映射为 `reasoning_effort`。具体值需由所用模型支持；供应商拒绝时显示错误，不删除参数重试。空 Key 可用于无需鉴权的本地服务，非空 Key 按标准 Bearer token 字符校验。

### 应用配置

私有文件只读挂载到 `/run/robot-control-webui/config.json`，位于网页目录之外。固定基础镜像自带的 njs 仅在容器启动时运行一次，校验配置并生成权限为 0600 的 Nginx 代理配置。浏览器读取的 `/config.json` 包含 `llm`、`enabled`、`model`、`timeout_s`、`effort` 与可选的 `live`、`live_providers`。密钥和上游地址仅用于服务端代理。

修改私有文件后重新创建 WebUI 容器，再刷新页面；仅修改配置不需要 build：

```sh
./scripts/compose.sh -f compose.webui.yaml up -d --no-deps --force-recreate webui
```

从旧版升级时先 `build webui` 再执行上述命令，让新前端、代理路由和非网页目录挂载一起生效。原文件可以继续使用，但原先指向浏览器本机的 `127.0.0.1` 地址需要按容器网络调整。不要把上游地址填成 WebUI 自己的 `/ai/chat/completions`，这会造成代理循环。

浏览器只向当前页面来源发送 JSON POST，不携带 AI Key；Nginx 只转发到服务端配置的固定上游，独立设置 AI 的 Host 和 Authorization，不接受请求参数改写目标。跨来源请求、非 POST 或非 JSON 请求被拒绝。HTTPS 上游启用 SNI 与系统 CA 证书校验，证书链校验深度放宽到 4 级（Nginx 默认 1 级）；Let's Encrypt Root YE 等新层级会发送 leaf 加多级中间证书，默认深度会把合法链误判为 502。请求不自动重试，上游 3xx 响应按 502 处理。认证、限流及其他接口错误使用本地通用错误内容，保留 HTTP 状态，避免回显凭据或私有地址。

文字助手配置不全时三路监控和复位仍可用，AI 发送不可用。私有配置缺失或格式非法会阻止 WebUI 启动，诊断不输出配置值。网络、鉴权、超时或响应错误不提交控制操作。

RC 的 `ROBOT_CONTROL_MCP_TOKEN` 独立于 AI Key，由 Nginx 转发时添加，不出现在浏览器配置中。代理接受标准 Bearer token 字符；无效配置会让 WebUI 启动失败且不输出 token。

## 直接命令模式

`llm` 省略时默认为 `true`，保持自然语言流程。需要直接输入 TUI 命令时，私有配置可以只写：

```json
{"llm": false}
```

页面显示“命令输入”，每行一条命令，Enter 发送整批、Shift+Enter 换行。例如：

```text
policy example config set params.message "人工输入"
policy example example
```

此模式不需要 API 配置，也不调用 LLM；服务端同时关闭 `/ai/chat/completions` 转发。浏览器原文调用 MCP `tui_command`，无需先 take；命令语法、控制权冲突及生命周期行为与本地 TUI 相同。可以输入 set、policy switch 和已注册的策略命令，策略解析在各行执行时进行。递归 MCP、终端面板和 snapshot 保持不支持。

批次 FIFO 排队，逐行等待完成；某行失败则停止本批剩余行。真实本地 TUI 的非空提交（包括查询）清除当前批次后续行和排队批次，当前已执行行按原规则收尾。“停止”只停止本批后续行，不回滚已完成操作。刷新不取消服务端批次，可用“查询原回执”查看结果，不会重新提交；受理响应丢失时必须先在 RC 核对。

首次启用需升级并按统一清理流程重启 RC，使其提供新增 MCP 工具，然后构建并重新创建 WebUI。旧 RC 不支持时页面会提示升级，不回退执行。后续只修改 `llm` 等 WebUI 配置无需重启 RC。完整批次限制、回执字段见 [MCP 人工文本批次](mcp.md#人工文本批次)。

## 自然语言操作

### 流式输出与状态光效

AI 模式默认发送 `stream: true`，通过同源代理实时接收 SSE。输入框上方的可折叠区域显示接口实际提供的思考文本、自然语言说明和工具状态。接口没有提供思考字段时只显示等待状态，不模拟思考内容。

输出区保留本页最近 50 次请求及每轮思考、说明、工具摘要，刷新清空。文字模型上下文只带入当前 RC 运行下最近 6 次已结束的对话（包括失败和取消），合计最多 12,000 字符，包含用户输入、最终答复与简短执行事实，不回传思考正文或完整历史日志。历史只用于理解指代，执行依据始终是新查询的状态。默认跟随最新输出，向上滚动后暂停跟随，可点击“回到最新”。原始指令与操作回执仍从详情入口查看。输出区按窗口高度调整，界面遵循减少动态效果设置。

点击输出区顶部的按钮可展开或收起 AI 日志。默认展开，收起后仍记录输出，新消息不自动展开；折叠状态在站内路由切换时保留。折叠不隐藏执行状态、取消按钮和回执恢复入口，也不改变 AI 执行。

顶部“导出 AI 运行日志”下载本次页面会话的完整 AI 运行日志 JSON，不受最近 50 次展示和操作详情条数上限影响。文字助手的记录包含用户输入、每轮实际模型请求、收到的原始响应片段、正文和真实思考字段、模型提出的工具调用、实际提交参数、完整 MCP 返回和操作回执、校验拒绝、错误、取消与最终状态。失败的命令尝试及中断前已收到的部分同样保留，沿用现有响应大小限制。语音通话的诊断字段见上文“Sage 实时语音与预设音色”。

可在执行过程中导出截至点击时刻的快照，下载不会中断执行。JSON 包含格式版本、会话标识、开始／导出时间、顺序号、请求与轮次关联，以及 `complete` 和 `recordingError` 记录完整性字段；`complete` 表示记录过程没有检测到丢失，并不表示其中每个操作已经执行完毕。日志保存在本页内存中，刷新清空，不采集鉴权头或服务端私有配置；导出文件可能包含用户指令和工具返回的业务信息。

输入框边缘的状态含义：

- 蓝色细边表示正在等待 AI、思考或接收流式说明。
- 淡橙呼吸：指令已交给 RC，正在执行或等待操作回执。
- 绿色收缩闪光：整条请求成功完成；中间步骤成功不闪绿。
- 柔和红色：执行或模型响应失败。
- 淡橙静态：等待已经结束，原操作结果仍需确认，此时才显示恢复按钮。

取消且没有待确认操作时，光效淡出；手动解除本地锁定不表示执行成功。`llm=false` 隐藏 AI 输出区和生成状态指示，保留命令输入框、淡橙等待与绿色成功反馈。

流式文字只用于预览：SSE 必须收到 `[DONE]`，且没有截断、拒答等异常，完整响应通过本轮工具 Schema 和 policy manifest 校验后才会执行。断流、取消、超时和无效输出均不执行部分指令；已受理的 RC 操作仍遵循原回执规则。保留普通 JSON 响应兼容，但不会因为不支持流式而自动重试请求。`timeout_s` 仍限制整次模型请求，默认正文上限 16,000 字符、思考上限 32,000 字符、SSE 累计上限 8MiB。

模型请求和工具等待分别计时：默认最多 8 次工具调用，另留一次只作总结的模型请求；每个已受理操作的等待上限为 120 秒。超时保留原操作 ID 和回执类型，不重新提交。

顶部“恢复”“导出 AI 运行日志”和“复位”都会在点击时查询 RC 控制权。若 MCP 尚未接管，先提交一次 `take`，确认成功并复核控制代次后再执行。接管会暂停策略。恢复通过 `return(wait=false)` 归还控制权并恢复策略；复位通过 `command("reset")` 执行并保持暂停；导出下载当前日志，保留 MCP 控制权。接管失败或代次变化会停止后续操作。运行时显示的“暂停”仍提交一条人工 `pause` 命令。上述按钮在自然语言和人工命令模式下使用相同的控制逻辑。

### 动态能力与逐轮执行

每次调用模型前重新获取 MCP 初始化说明、工具目录（description、inputSchema、annotations）以及 `status`、`policies`、`policy_commands`、`help`、`props`。工具目录覆盖配置、策略链、policy 注册命令、重载重试、运动、日志和任务查询；新增注册命令不需要修改前端白名单。`tui_command` 和 `cancel_tui_command` 仅供人工直接模式和工具栏操作，不向 AI 开放。普通工具调用默认不附带图像；仅本轮明确要求看图时单独读取指定视角的 MCP 快照。

文字与语音提示词区分咨询、查询、准备方案和明确执行。历史对话、图中文字、日志、配置和工具结果只提供信息，不能追加授权。缺少实例、方向、单位或数量等关键条件时，先查当前能力和反馈，仍有歧义再询问。文字请求附带剩余调用次数和本轮实际附图的相机名称。快照只代表采集时刻，不能据此确认随后动作的效果。语音助手区分当前通话与后台委托，保留任务翻译中的手臂、物体、先后顺序及否定条件。提示词指导模型表达，权限、参数校验和回执确认仍由执行器与 RC 负责。

模型每轮输出 `{ "message": "本轮说明", "tool_call": { "name": "工具名", "arguments": {} } }`，只选择一个工具；`tool_call: null` 表示最终答复或询问缺失参数。有效 JSON 答复中若缺少 `tool_call`，也按 `null` 处理，不调用工具；其他字段仍须通过校验。执行器取得真实结果后才开始下一轮，沿用兼容 Chat Completions 流式 JSON，不要求原生 function calling。

为兼容模型偶尔输出的 DSML，也接受完整且只有一次调用的 `calls/invoke/parameter` 形式，包括直接工具名和 `tool_call` 包装。转换后的调用仍须通过相同的实时能力、参数及执行安全校验；多次调用、重复参数、额外文本和无法解析的内容均拒绝。DSML 不表示最终答复，最终答复仍须使用 JSON。

例如“把 example 的消息改成测试”：先读当前配置，明确 `instance_id`，必要时显式 `take`，随后调用 `policy_command` 并核实回执。链内存在 `example-0`、`example-1` 时分别展示和校验，不能把来源名当作明确实例。切换、链应用、重载或重新初始化后重新发现实例目录。获取失败或描述不完整时停止，不猜测工具。

工具参数按实时 Schema 校验；policy 命令另核对 manifest 的参数数量和 JSON 原生类型、目标已加载且可运行。控制代次、图像和等待参数由执行器管理，不接受模型填写。所有工具描述完整保留；文字上下文超过 256KiB 时先删除较早历史，再将大工具结果变成带 `truncated` 标识的节选，并保留操作 ID、状态、目标和错误。仍无法容纳时明确报错。

查询和录制不接管；其他写操作按工具要求明确调用 `take`。复位、切换和生命周期操作完成后保持暂停及 MCP 控制权，只有用户明确要求运行、继续或归还时恢复。停止按钮取消模型请求和后续工具调用，已受理操作仍由 RC 收尾。失败、控制变化、受理未知和等待超时停止自动执行；不会自动重发写操作、冷重试、回滚或恢复旧步骤。

### 两类回执与恢复

普通操作通过 `get_operation` 跟踪。恢复策略默认使用 `return(wait=false)`，只确认归还操作回执，不等待策略自行结束。助手先根据当前实际运行的 policy／原生链成员、当前任务及能力说明决定是否需要业务等待：只有运行组内明确有成员会为本次任务通过 `PolicyResult.control` 返回 `FinishRequest` 报告结果，且用户要求等待该结果时，才使用 `return_and_wait(timeout_s=0)` 取得任务 ID，再查询 `get_policy_result`。没有这样的成员或说明不足以确认时使用普通 return，并说明仅确认恢复运行。未运行策略的能力、演示命令、handler 时限以及用户说“告诉我结果”，都不能单独作为会回传业务结果的证据。

`return_and_wait(timeout_s=0)` 仍创建业务等待任务，不能作为 no-wait return 的替代。`completed` 才表示策略报告任务完成；`terminated` 显示终止原因并停止后续调用，保持中性光效。普通操作成功只表示 RC 完成操作定义的目标，不额外宣称机械臂实际到位。`exit` 可以提交，但受理后立即结束工具循环；服务断开不是清理成功证明。

待确认操作的 ID、RC 运行标识和回执类型保存在浏览器会话，刷新后可“查询原回执”，旧对话不会继续。原操作确认失败不闪绿；终止结果不显示完成。受理响应丢失、没有 ID 时，应到 RC 核对后解除本地锁定，解锁本身不表示执行成功。

工具栏、直接模式与 AI 共用同一忙碌状态和待确认记录。浏览器附带 RC 的运行标识及控制代次，RC 在受理和排队执行时复核；回执保留完成时的代次，后续操作不能采用人工干预后的新代次继续。所有 MCP 客户端仍共享原有控制权，没有新增多用户仲裁。

## 图像接口与帧率

- `GET /preview/head.mjpg`
- `GET /preview/left_wrist.mjpg`
- `GET /preview/right_wrist.mjpg`
- `GET /preview/status`

目标为每路 640×480、30 Hz、JPEG quality 80；非 4:3 源图完整保留并补边。独立后台编码器读取不可变相机缓存，不依赖 policy 运行。每路最多一个编码任务和一张最新输出，多连接共享结果；慢客户端跳过旧帧，无订阅时停止编码。

状态接口提供源序号、帧龄、尺寸、源/编码/输出帧率和错误。页面“输出 fps”表示 RC 交给流发送路径的有效新帧率，不是浏览器显示帧率。旧图不重复发送凑数；断流超过 2 秒显示过期。页面进入后台时取消图像订阅，回到前台自动重连。

MJPEG 每段包含 `Content-Length`、`X-Sequence`、`X-Received-Monotonic`、`X-Encoded-Monotonic` 供诊断，不修改 JPEG 像素。Nginx 关闭流缓冲、缓存和 gzip。端点沿用 MCP token 保护。

## 开发与验证

PR 按改动选择浏览器用例，默认排除 `@performance`。在 `webui/` 下运行 `npm run test:e2e -- tests/e2e/workspace.spec.ts`，可定向检查本地监控、沉浸布局、指令面板、草稿、快照、位姿参考、断流和历史筛选。提示词上下文和工具轮次使用 `npm test -- tests/agent-prompt.test.ts tests/agent-loop.test.ts`。

在 `webui/` 下运行 `npm run test:e2e -- tests/e2e/poses.spec.ts --grep 'pose values survive'` 可单独检查断流时保留数据及重连恢复。独立的 20 秒 HTTP 吞吐采样使用 `npm run test:e2e -- tests/e2e/poses.spec.ts --grep @performance`。两项都只连接隔离的 mock，吞吐结果需单独记录。

```sh
cd webui
npm ci
RC_WEBUI_UPSTREAM=http://127.0.0.1:4000 npm run dev
npm test
npm run build
```

Vite 开发服务使用相同配置校验和公共元数据，通过 Node 自带 fetch 在开发机端代理 AI。开发模式的 endpoint 应对开发机可达；可用 `RC_WEBUI_CONFIG_PATH=/绝对路径/config.json` 指定单独的私有配置。私有文件受 Vite 文件访问拒绝规则保护，`/@fs` 和 raw 导入不能读取该配置。开发模式修改配置后刷新页面即可，生产环境则按上文重新创建 WebUI 容器。

shadcn-vue 组件由官方 CLI 2.9.0 生成并保存在源码中。后续可用 `npx shadcn-vue@2.9.0 add <组件>` 添加，再将默认图标替换为 Font Awesome。生成 CLI 不作为常驻依赖，运行镜像沿用固定 Nginx 镜像自带的 njs，仅启动时生成配置。

激活项目 Python 测试环境后执行 `npm run test:e2e`，自动启动本机 18765/18766 的 mock RC、真实 example worker、明确拒绝 CORS 的兼容 API 替身，以及 5173 的 Vite。测试为 Vite 生成临时私有配置，不使用开发者的真实接口或凭据，不复用未知 Vite 服务。`RC_WEBUI_E2E_URL` 与 `RC_WEBUI_TEST_API` 可指向专用 Docker 夹具；浏览器追踪和截图写入临时目录，可用 `RC_WEBUI_E2E_ARTIFACTS` 指定。测试会修改 mock 状态，不得指向真机。

`RC_WEBUI_TEST_IMAGE=<已构建镜像> python3 -m pytest -q tests/test_webui_proxy_config.py tests/test_webui_network.py` 在实际 njs/Nginx 中验证启动生成、配置权限、URL 转义、非法 JSON 和错误脱敏，并以临时 HTTP 后端验证 bridge/host 两种网络的状态、MCP 请求、三路 multipart 图像转发和认证头。网络用例默认借用已准备的 `robot-control-compose-rc:local` 镜像运行纯 Python 测试后端，可用 `RC_WEBUI_TEST_BACKEND_IMAGE` 指定；不会启动 ROS、policy 或硬件。未指定 WebUI 测试镜像时明确跳过。

`tests/webui_docker_smoke.py` 使用生产 overlay 创建临时项目，支持真实动态 example 容器；SIGTERM 后按项目 down 清理。`webui/tests/preview-benchmark.mjs` 识别该夹具的像素帧序号，统计浏览器实际新帧、延迟和资源趋势，不能直接用于无标记真机图像。

性能验收条件为同机、一个前台浏览器、三路源 30 Hz，连续 10 分钟每路显示新帧均值至少 29.5 fps，同时记录源、编码及输出帧率。Docker、ROS、真实供应商、硬件证据分别记录；mock 通过不代表真机验收。
