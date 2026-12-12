# robot-control-compose

把**机器人控制循环（RC）**、**硬件连接层（Connector）**与**策略模型（Policy）**解耦到独立 Docker 容器中的双臂机器人控制与策略执行框架。

真机部署最常见的痛点，是 ROS 1 / ROS 2、不同版本的 Python / PyTorch / CUDA 以及各类 VLA / LLM 策略无法和平共处。`robot-control-compose` 让每个策略和每种硬件连接器都运行在各自锁定的镜像与隔离进程中，把控制周期、限速、控制权、录制、监控和异常回收统一交给 RC；与此同时，每个策略本质上只是一个普通的 Python `BasePolicy` 类——**既能放进容器跑真机闭环，也能脱离 Docker 直接在本地脚本或 Jupyter Notebook 中离线调试与评测**。

> 当前版本 RC / `rc-policy-sdk` `0.20.0`（Policy API v2、bundle v2、配置 schema 3）。内置 **16** 个可执行策略来源，支持 `mock`、`acone`、`lift2`，源码部署另提供 [MuJoCo 和 Isaac Sim 的 ACOne 仿真接入](docs/simulation.md)（实验性，部署机需单独验收）。

## 接下来可以做什么？

| 你的目标 | 建议入口 | 关键依赖 / 环境 |
| --- | --- | --- |
| **无硬件，先跑通体验完整流程** | 用 `mock` 模拟双臂 + `hold` / `example` 启动，见 [准备与运行](#准备与运行) | 本地 Linux Docker 宿主 |
| **本地测试 MuJoCo 或查看 ACOne 三维场景** | [原生 MuJoCo](docs/simulation.md#原生-mujoco)，从 `python3 scripts/mujoco_native.py setup` 开始 | macOS 或 Ubuntu，无需运行 RC 和 Docker |
| **接真机或搭配 WebUI / MCP 使用** | 接入 `acone`（ROS 2）/ `lift2`（ROS 1）、启用三路监控 WebUI 或外部 Agent，见 [真机与扩展部署](#真机与扩展部署) | Linux Docker + 现场已启动的机器人驱动 |
| **本地离线回放 / Notebook 调试策略** | 不起 Docker，直接用 `OfflinePolicySession` 或裸类调用，见 [本地离线与 Notebook 调用](#本地离线与-notebook-调用) | Python ≥ 3.10 + `rc-policy-sdk`（core 仅依赖 NumPy） |
| **编写、迁移或接入自己的策略** | 按 bundle v2 实现 `BasePolicy` 子类并注册来源目录，见 [编写或接入自己的策略](#编写或接入自己的策略) | [策略作者规范](docs/policy-authoring.md)、[0.20.0 迁移说明](docs/releases/0.20.0.md) |

---

## 系统是怎么组织的

```mermaid
flowchart LR
  subgraph UI["控制与观测入口"]
    TUI["终端 TUI (attach.sh)"]
    WebUI["可选 WebUI (三路监控 / 语音 / AI)"]
    MCP["外部 Agent (HTTP /mcp)"]
  end

  subgraph Core["基础 Compose 服务"]
    RC["robot-control / RC (CPython 3.14t · 无 ROS)"]
    IPC["ipc-anchor (共享 IPC 命名空间与 Socket 卷)"]
  end

  subgraph Dynamic["由 RC 按需拉起的动态容器"]
    Conn["Connector (mock / acone ROS 2 / lift2 ROS 1 / mujoco / isaacsim)"]
    Pol["Policy Worker (单策略或原生链 a-0 → b → a-1)"]
  end

  Robot["真机 / ROS 仿真 / 模拟双臂"]

  TUI <--> RC
  WebUI <--> RC
  MCP <--> RC
  RC --- IPC
  RC <-->|"状态 · FIFO 动作 · 图像描述符"| Conn
  Conn <--> Robot
  RC <-->|"观测 · 动作块 · 生命周期事务"| Pol
  RC -.->|"RC 图像池 · Policy 只读映射"| Pol
```

几个贯穿全项目的设计原则：

- **核心无 ROS、依赖完全隔离**：RC 使用无 ROS 的自由线程 CPython 3.14t + NumPy 2；每个 Connector 与 Policy 各自锁定 Python / ROS / CUDA 镜像，切换策略或升级模型不会污染主控环境。
- **控制权与周期收口在 RC**：Connector 只做两件事——查状态取图、按 FIFO 把目标发给设备；控制频率、限速、动作消费、暂停/恢复与多端控制权仲裁全部由 RC 控制线程统一负责。
- **只读共享内存传图，显式租约回收**：图像仅在 RC 请求后写入只读 POSIX 共享内存，通信通道只传描述符；内存只在收到明确释放确认或证明旧执行进程树已退出后才回收，不会把连接断开误判为安全退出。
- **同一套 `BasePolicy` 类，在线离线通用**：策略状态保存在对象自身，SDK core 仅依赖 NumPy（在线环境再加 `host` extra 引入 `posix-ipc`），本地评测与容器上线运行同一份公开类代码。

---

## 准备与运行

> 在线 Docker 部署面向**本地 Linux 宿主**（其他平台的测试证据单独记录）。项目不自动启动厂商硬件驱动，模拟测试通过也不等同于真机验收。

### 1. 首次零硬件体验（Mock + Hold）

下面 4 步即可在无真机、无 ROS、无 GPU 的环境下跑起完整 RC 与动态策略容器：

```bash
# 1. 为宿主 python3 安装锁定的 YAML 依赖（仅首次需要）
python3 -m pip install --require-hashes --only-binary=:all: -r requirements/setup.lock

# 2. 准备 hold 策略与无 ROS 的 mock connector（自动从 .example 生成缺失的本地配置）
./setup.sh --policies hold --connectors mock

# 3. 首次构建 RC 与 ipc-anchor 两个基础镜像
./scripts/compose.sh build ipc-anchor robot-control

# 4. 启动基础服务并接入交互终端
./scripts/up.sh
./scripts/attach.sh
```

基础 Compose 启动 `robot-control` 与 `ipc-anchor`。首次使用随仓库提供的 mock 配置时，RC 连上模拟设备后会加载 `hold`，并处于暂停状态。`hold` 的目标是保持当前姿态。进入 RC 终端后，可以逐行输入：

```text
policy list
policy help hold
resume
pause
exit
```

`pause` 暂停策略执行，已经提交的设备目标仍会执行。已有部署启动时沿用本机 `configs/rc.mock.yaml`，其中 `startup_policy: null` 表示连接后保持空策略。

如果想体验配置热更新、异步推理、原生双实例链（`example_chain`）、录制与 MCP 交接，可用 `--policies hold,example` 同时准备两份镜像，进入 RC 终端后运行 `policy switch example`。具体操作见 [example 使用说明](policy/example/README.md)。

### 2. 安全停止与常用运维脚本

停止部署时**始终使用项目自带的 `./scripts/down.sh`**，不要直接跑裸 `docker compose down`——动态策略运行在独立的 Compose project 中，只有统一入口会依次关闭 RC、证明动态策略及外部资源退出，再安全回收基础设施与附加容器（不删除镜像和命名卷）。

```bash
# 安全停止并清理当前部署的全部容器及动态策略
./scripts/down.sh
```

日常高频操作的 4 个快捷脚本（均可从任意工作目录调用，沿用 `SETUP_PYTHON`）：

| 命令 | 作用 | 示例 |
| --- | --- | --- |
| `./scripts/up.sh [覆盖文件...]` | 先按 `down.sh` 清理当前部署，再以 `compose.yaml` + 覆盖文件顺序 `up -d` | `./scripts/up.sh compose.acone.yaml compose.webui.yaml` |
| `./scripts/attach.sh` | 固定连接 `robot-control` 交互终端（不接收参数） | `./scripts/attach.sh` |
| `./scripts/build.sh <目标>` | 只构建单个服务、策略来源或 connector（`rc` 为 `robot-control` 别名） | `./scripts/build.sh rc`<br>`./scripts/build.sh example`<br>`./scripts/build.sh connector:acone` |
| `./scripts/down.sh` | 统一退出证明与资源回收，自动清理 WebUI / 仿真等孤立容器 | `./scripts/down.sh` |

需要透传额外 Docker Compose 参数时，使用底层包装 `./scripts/compose.sh`。详细配置与镜像规则见 [部署与配置准备](docs/setup.md)。

### 真机与扩展部署

- **连接 ACOne（ROS 2 Humble）**
  ```bash
  ./setup.sh --policies hold,example --connectors acone
  # 按现场修改 connector/acone/devices/robot-main.yaml 后启动：
  ./scripts/up.sh compose.acone.yaml
  ./scripts/attach.sh
  ```
- **连接 LIFT2（ROS 1 Noetic）**
  支持双臂及夹爪关节控制、末端状态查询与三路 RGB（不支持 `epos` 控制）：
  ```bash
  ./setup.sh --policies example --connectors mock,lift2
  # 在 connector/lift2/devices/robot-main.yaml 中填写 ros_master_uri 与 ros_ip 后：
  ./scripts/up.sh compose.lift2.yaml
  ```
  也可在运行中通过 `connector switch lift2` 热切换设备，详见 [connector 公约](docs/connectors.md)、[热切换](docs/connector-switching.md) 与 [LIFT2 说明](docs/lift2.md)。
- **启用 WebUI 三路监控、AI 助手与语音控制**
  独立 Vue + Nginx 静态容器（默认地址 `http://127.0.0.1:8080/monitor`），提供左腕/头部/右腕三路 640×480 MJPEG 监控、位姿曲线、自然语言控制、麦克风听写与实时语音通话；也可设置 `"llm": false` 纯按行提交 TUI 命令批次：
  ```bash
  test -f webui/config.json || install -m 600 webui/config.json.example webui/config.json
  ./scripts/build.sh webui
  ./scripts/up.sh compose.webui.yaml   # 可与 compose.acone.yaml 等覆盖文件叠加
  ```
  详见 [WebUI 监控与位姿曲线](docs/webui.md)。
- **通过 MCP 接入外部 AI Agent**
  RC 默认监听 Streamable HTTP `/mcp`（端口 `4000`），TUI 内也可通过 `mcp <工具> <JSON>` 直接调用。MCP 默认只读（录制开关与人工文本批次 `tui_command` 为明确例外）；写操作需先 `mcp take` 获取控制权，若策略在 `PolicyResult` 中返回 `FinishRequest`，还可用 `mcp return_and_wait` 等待任务结果。详见 [MCP 管理与控制](docs/mcp.md)。

---

## 本地离线与 Notebook 调用

不需要 Docker、ROS 或 RC 宿主，就可以在策略自己的 Python 环境中直接导入并运行任何内置 `BasePolicy` 类：

```bash
python -m pip install -e packages/policy-sdk -e policy/hold
```

```python
from pathlib import Path
import numpy as np
from rc_hold_policy import HoldPolicy
from rc_policy_sdk import PolicyImages
from rc_policy_sdk.offline import OfflinePolicySession

config = {
    'schema_version': 3,
    'id': 'hold-offline',
    'execution': {'mode': 'sync', 'call_every_actions': 1, 'control_mode': 'qpos'},
    'params': {'chunk_size': 8},
    'hot_reloadable': [],
}
images = PolicyImages.from_arrays(
    {'head': np.zeros((480, 640, 3), dtype=np.uint8)},
    timestamps={'head': 0.0},
)

with OfflinePolicySession(
    HoldPolicy,
    config=config,
    source_id='hold',
    policy_root=Path('policy/hold'),
) as session:
    result = session.step(
        {'qpos': np.zeros(14)},
        [],
        images,
        observation_id='frame-0001',
        consumed_actions=0,
        control_epoch=1,
    )
    session.configure('params.chunk_size', '4')
    session.reset()
    session.resume()
```

`OfflinePolicySession` 与在线 Worker 共用同一套纯 `PolicySession` 生命周期内核，托管配置事务、命令执行、暂停状态机与退出清理。如果你需要极简单元测试或完全掌控每轮 `PolicyCall` 时序，也可以直接裸调 `BasePolicy`；完整示例、依赖注入与三级合同检查见 [直接调用、离线 Session 与 Notebook](docs/policy-offline.md)。

---

## 核心能力与运行机制

- **原生策略链（Native Chain）**
  链配置本身不额外创建容器，而是在切换时把来源列表展开为独立运行实例——例如 `[a, b, a]` 会启动三个独立容器 `a-0 → b → a-1`，各自拥有执行进程、Policy 对象与 context 绑定，重复的 `a` 实例共用同一来源镜像。命令、监控和配置保存均按精确实例寻址（如 `monitor a-0`、`policy a-0 config save`），也可在 TUI 中用 `policy manage` 交互编辑链。
- **分层配置与无感热重建**
  - **策略参数**：`policy <实例> config set <key> <value>` 把原始值交给策略的 `configure()` 解析；按参数性质决定直接生效、触发 `reset`，还是在原进程内执行 `reinitialize`（保留容器与已加载模块，仅销毁旧 Policy 对象并重建新 context 绑定）。`policy <实例> config save` 显式写回来源 YAML（保留注释与格式）。
  - **RC 参数**：`config rc show / set / save` 编辑草稿并落盘，重启生效。
  - **设备热切换**：`connector switch <profile>` 更换机器人连接时，仅清除旧设备状态并保留已加载的模型，完成后暂停等待 `resume`。
- **统一终端、监控、录制与全局状态**
  - 本地 TUI、headless 与 MCP `command(line=...)` 共用一套 [统一命令树](docs/commands.md)，终端支持历史虚影、Tab 候选菜单、参数提示、相机预览（`camera`）与策略监控面板（`monitor <实例>`）。
  - 支持连续录制（`record start / stop`）与快照（`snapshot`），完整留存关节反馈、实际下发动作、策略推理追踪与原图，见 [连续录制与推理追踪](docs/recording.md)。
  - 内置跨策略共享的 JSON 状态字典（`global show / set / remove` 与 `services.globals`），策略切换时保留，退出时保存至 `global.env`，见 [全局共享状态](docs/global-state.md)。

---

## 内置策略一览（16 个来源）

每个可执行策略独立持有自己的业务代码、依赖锁文件与镜像定义；模型权重与供应商密钥均从外部挂载或保存在忽略的本机配置中，不进入仓库。各来源的 Python 导入路径与模板索引见 [外部策略与 16 来源公开类清单](docs/policy-sources.md#可安装的公开类)。

| 类型 | 来源与说明 |
| --- | --- |
| **基础与范例** | [hold](policy/hold/README.md)（保持当前姿态） · [example](policy/example/README.md)（全特性范例策略，Python 3.14；附原生双实例链 `example_chain`） |
| **本地 VLA 与视觉历史** | **Qwen**：[qwen35_single](policy/qwen35_single/README.md)（单阶段） · [qwen35_twostage](policy/qwen35_twostage/README.md)（两阶段）<br>**A2 异步优化**：[a2_optimized](policy/a2_optimized/README.md)（ACOne） · [a2_optimized_lift2](policy/a2_optimized_lift2/README.md)（LIFT2）<br>**π0.5**：[pi05](policy/pi05/README.md)（ACOne） · [pi05_lift2](policy/pi05_lift2/README.md)（LIFT2） |
| **MaaS 远端模型服务** | [a2_maas](policy/a2_maas/README.md)（CPU 容器连独立 GPU 服务，多实例共享权重） · [sage_maas](policy/sage_maas/README.md) / [sage_maas_lift2](policy/sage_maas_lift2/README.md)（百工 A2） · [internvla_maas](policy/internvla_maas/README.md)（WebSocket 动作块） · [openwam_maas_acone](policy/openwam_maas_acone/README.md) / [openwam_maas_lift2](policy/openwam_maas_lift2/README.md)（OpenWAM） |
| **LLM 决策与检测** | [llm_direction](policy/llm_direction/README.md)（LLM 离散动作策略） · [llm_failure](policy/llm_failure/README.md)（异步失败检测，原样透传动作，周期性结合历史图像检测，由后续 `step` 返回 `FinishRequest` 报告终止） |

---

## 编写或接入自己的策略

> 首次开发策略，请按 [从零编写并运行一个策略](docs/build-a-policy.md) 实操教程完成模板创建、离线校验与 mock 联调。

新增策略无需改动 RC 代码、setup 白名单或基础 `compose.yaml`。每个策略来源是一个独立的 bundle v2 目录（目录名即 `source_id`）：

```text
policy/my_policy/
  pyproject.toml          # 独立 Python 包，导出 BasePolicy 子类
  bundle.json             # bundle v2 / Policy API v2 与 SDK 版本声明
  main.py                 # 仅导出包中的同一公开类（as Policy）
  policy.yaml.example     # 配置模板（运行使用本机 policy.yaml）
  src/<owned_package>/    # 本策略的业务实现
  tests/                  # contract_case.py 与 direct 合同测试
  compose.yaml            # 恰好一个 policy 服务，显式声明 image
  compose.dev.yaml        # 可选：按来源启用本机源码覆盖
  Dockerfile              # 可选：镜像构建定义
```

准备好目录后，执行两步即可上线切换：

```bash
./setup.sh --policies my_policy          # 构建或准备镜像，生成缺失配置
# 在 RC 终端中执行：policy switch my_policy
```

- **接入仓库外的策略目录**：用 `./setup.sh --policy-source my_policy=/path/to/my_policy --policies my_policy`（或在 RC YAML 的 `policy_sources` 中登记）。
- **开发期免反复重建镜像**：用 `./setup.sh --policies my_policy --policy-dev my_policy` 按来源挂载本地源码，改动后冷重载对应实例即可生效；切回纯镜像用 `--image-only`。

完整生命周期、能力声明、`PolicyResult` 控制意图、表格日志与外部目录规则见 [策略作者规范](docs/policy-authoring.md) 与 [外部策略与配置迁移](docs/policy-sources.md)。

---

## 测试与验证

日常改动优先跑与改动直接相关的定向单测和三级策略合同检查：

```bash
# 校验单个策略的 bundle、隔离直接调用（python -I）或真实 POSIX 共享图像
python3 scripts/release/check_policy.py --path policy/hold --level direct --python /path/to/env/bin/python
python3 scripts/release/check_policy.py --path policy/example --level ipc --python /path/to/host-env/bin/python
```

本轮获得全量验收授权后，按改动范围选择对应入口。验收报告存放在本机 `dist/verification/`。

- RC 内部改动：`python3 scripts/test_scope.py`
- 指定策略实现、配置或依赖改动：`python3 scripts/test_scope.py --policy <来源名>`
- RC ↔ SDK / Policy 公共契约改动：`python3 scripts/test_scope.py --interface`

详细测试分层、候选发布门禁与真机验收边界见 [测试与验收](docs/testing.md)。

---

## 文档导航

| 主题 | 文档 |
| --- | --- |
| **部署与发布** | [部署与配置准备](docs/setup.md) · [Ubuntu 22.04 从零部署](docs/ubuntu22-amd64-from-scratch.md) · [发布指南](docs/release.md) · [候选兼容性](docs/compatibility.md) · [升级与回滚](docs/upgrade.md) |
| **设备连接** | [connector 公约](docs/connectors.md) · [connector 热切换](docs/connector-switching.md) · [LIFT2 connector](docs/lift2.md) |
| **交互、监控与录制** | [统一命令树](docs/commands.md) · [WebUI 三路监控与语音控制](docs/webui.md) · [MCP 管理与控制](docs/mcp.md) · [策略监控](docs/policy-monitor.md) · [连续录制与推理追踪](docs/recording.md) · [全局共享状态](docs/global-state.md) |
| **策略开发与验证** | [策略作者规范（Policy API v2）](docs/policy-authoring.md) · [直接调用、离线 Session 与 Notebook](docs/policy-offline.md) · [外部策略与 16 来源公开类清单](docs/policy-sources.md) · [0.20.0 迁移说明](docs/releases/0.20.0.md) · [测试与验收](docs/testing.md) |
