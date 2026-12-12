# 从零编写并运行一个策略

本教程带你在**无 GPU、无真机**的环境下，基于仓库内置的最小参考策略 [`policy/hold`](../policy/hold/README.md)，新建一个名为 `steady_pose` 的策略来源，完成核心类编写、离线合同校验，并在 Linux Docker `mock` 环境中完成加载、切换与清理。

`steady_pose` 每次读取实测位置 `state['qpos']`，把它重复 `T` 次作为保持目标。每行 14 个值按左臂 6 个关节、左夹爪、右臂 6 个关节、右夹爪排列。离线检查可以逐行对照输入，最后再让 RC 把目标发送给 mock。

前四节在仓库根目录使用 Bash、Git、tar 和 Python 3.10 或更新版本。第 5 节需要本地 Linux Docker 宿主，交互命令在 RC 终端中输入。

---

## 1. 从 Git 跟踪模板创建 `steady_pose`

在仓库根目录新建来源目录。`git archive` 提取当前提交中的模板，本机生成的 `policy.yaml` 和缓存留在原目录。

```bash
# 宿主机 shell（在仓库根目录执行）
mkdir policy/steady_pose &&
  git archive HEAD:policy/hold | tar -x -C policy/steady_pose &&
  mv policy/steady_pose/src/rc_hold_policy policy/steady_pose/src/rc_steady_pose
```

接下来统一替换来源命名。整个教程使用同一组约定名称，确保跨文件一致：

| 角色 | 原值（`hold`） | 新值（`steady_pose`） |
| --- | --- | --- |
| 来源 ID / 目录名（`source_id`） | `hold` | `steady_pose` |
| Python 包名 | `rc_hold_policy` | `rc_steady_pose` |
| 公开策略类 | `HoldPolicy` | `SteadyPosePolicy` |
| Python distribution 名 | `rc-hold-policy` | `rc-steady-pose-policy` |
| Docker 镜像标签 | `robot-control-compose-hold:local` | `robot-control-compose-steady-pose:local` |
| 容器内策略目录 | `/workspace/policy/hold` | `/workspace/policy/steady_pose` |

按下面清单逐文件更新命名（其余文件原样沿用，不要删除）：

| 文件 | 需要修改的位置 |
| --- | --- |
| `src/rc_steady_pose/__init__.py` | `HoldPolicy` → `SteadyPosePolicy`（`import` 与 `__all__`） |
| `src/rc_steady_pose/policy.py` | 类名 `HoldPolicy` → `SteadyPosePolicy`，两处错误提示中的 `hold` → `steady_pose` |
| `main.py` | `from rc_steady_pose import SteadyPosePolicy as Policy` |
| `pyproject.toml` | `name = "rc-steady-pose-policy"`，`description = "steady_pose Policy class for online and offline execution"` |
| `bundle.json` | `"source_id": "steady_pose"`，`"image_policy_root": "/workspace/policy/steady_pose"` |
| `policy.yaml.example` | `id: steady_pose` |
| `Dockerfile` | 末尾三处路径/标识改为 `steady_pose`（`WORKDIR`、`PYTHONPATH`、`CMD`，见第 3 节） |
| `compose.yaml` | `image: robot-control-compose-steady-pose:local` |
| `compose.dev.yaml` | `target: /workspace/policy/steady_pose` |
| `tests/test_direct_contract.py` | 导入 `SteadyPosePolicy`、`source_id='steady_pose'`、构造 `SteadyPosePolicy()` |
| `README.md`（可选） | 按需把标题与命令中的 `hold` 改为 `steady_pose` |

以下文件**原样沿用**，无需修改：

- `.dockerignore`、`LICENSE.md`（沿用模板许可；对外分发时按许可保留署名并注明改动）
- `build-requirements.in` / `build-requirements.lock`、`requirements.in` / `requirements.lock`
- `tests/contract_case.py`（自动通过 `main.py` 与 `policy.yaml.example` 加载策略，将 `params.chunk_size` 设为 `3` 并用 `expect_joints(3)` 断言返回 `3×14` 保持动作）
- `tests/test_callbacks.py`（自动按当前目录运行合同检查）

---

## 2. 编写入口与核心 `BasePolicy` 类

### 2.1 包导出与 `main.py`

`policy/steady_pose/src/rc_steady_pose/__init__.py`：

```python
from .policy import SteadyPosePolicy

__all__ = ["SteadyPosePolicy"]
```

`policy/steady_pose/main.py` 只转发包中的同一个公开类，不创建全局单例、不加载模型：

```python
from rc_steady_pose import SteadyPosePolicy as Policy
```

### 2.2 核心策略实现

在 `policy/steady_pose/src/rc_steady_pose/policy.py` 中找到已改名的 `SteadyPosePolicy(BasePolicy)`。模板已经实现了配置校验和 `configure`。本例只需核对或替换类内的 `step` 方法。读者接入自己的推理逻辑时，也从这里生成每轮的动作块。

```python
    def step(self, state, action_chunk, images, *, call):
        qpos = np.asarray(state['qpos'], dtype=np.float64).reshape(14)
        chunk_size = self.policy_config['params']['chunk_size']
        actions = np.repeat(qpos[None, :], chunk_size, axis=0)
        return self.make_result(actions)
```

写自己的策略逻辑时，先记住这五个关键点：

1. **资源生命周期**。本例直接继承基类的初始化和关闭方法。接入模型时，保留无参轻量构造，在 `initialize(self, config, *, services)` 中先调用 `super().initialize(config, services=services)`，再从 `services.policy_root` 解析资源路径并加载模型。在 `close()` 中释放已获取的资源并调用 `super().close()`，确保初始化中途失败或重复关闭也能清理。
2. **`action_chunk` 的角色**：RC 或上游环节传入的剩余待执行动作；本例忽略它直接保持实测 `qpos`，若编写后处理或透传策略则会读取它。
3. **`images` 的只读借用约束**：`images` 是相机名到只读 NumPy 数组的映射（附 `images.metadata[name]` 采集时间戳）。在线模式下它直接借用 RC 的 POSIX 共享内存，只在本次 `step` 期间有效；**如果要在跨轮历史或后台线程中保留图像，必须显式 `images['head'].copy()`**。
4. **`call` 的角色**：每轮新建的只读 `PolicyCall` 元数据（含 `observation_id`、`consumed_actions`、`control_epoch`、`config_version`、`context_id`）。追踪执行进度时读取设备已确认消费的 `call.consumed_actions`，不要用 `step` 调用次数代替。
5. **用 `self.make_result(...)` 返回结果**：`step` 必须返回 `PolicyResult`，不能直接返回裸 NumPy 数组。`self.make_result(actions)` 会按活动 `execution.control_mode` 校验形状为有限非空 `T×14` 并复制冻结；需要主动暂停或报告任务结束时，可在第二个参数传入 `PauseRequest` / `FinishRequest`（见 [策略作者规范](policy-authoring.md#每轮输入与完整结果)）。

---

## 3. 核对配置、Bundle 与容器打包

上线前核对四个版本锚点保持一致：**bundle v2**、**Policy API v2**、**`rc-policy-sdk` `0.20.x`**、**配置 schema 3**。

### `bundle.json`

```json
{
  "bundle_version": 2,
  "source_id": "steady_pose",
  "policy_version": "0.2.0",
  "sdk_requirement": ">=0.20.0,<0.21",
  "required_capabilities": [],
  "entry_file": "main.py",
  "image_policy_root": "/workspace/policy/steady_pose",
  "config_schema_version": 0,
  "migration_entry": null,
  "contract_entry": "tests/contract_case.py:build_case",
  "assets": [],
  "entry_class": "Policy",
  "policy_api_version": 2
}
```

### `policy.yaml.example`（仅展示开头）

```yaml
schema_version: 3
id: steady_pose
execution:
  mode: sync
  call_every_actions: 2
  control_mode: qpos
params:
  chunk_size: 50
```

`id` 必须与目录名和 `bundle.json` 的 `source_id` 完全相同。这里 `chunk_size: 50` 决定一次 `step` 返回 50 行目标，`call_every_actions: 2` 表示 RC 每消费两个目标就再次调用策略。运行期读取本机 `policy.yaml`，第 5 节的 `./setup.sh` 会从模板补齐缺失的文件。

### `Dockerfile`、`compose.yaml` 与 `compose.dev.yaml`

- **`Dockerfile`**：沿用 `hold` 的 `python:3.14-slim-bookworm` 多阶段构建与锁文件，只更新末尾 5 行中的目录、模块路径与默认 socket：
  ```dockerfile
  WORKDIR /workspace/policy/steady_pose
  COPY . ./
  ENV PYTHONPATH=/workspace/policy/steady_pose/src
  ENTRYPOINT ["python", "-m", "rc_policy_sdk.host"]
  CMD ["--host-id", "steady_pose", "--socket", "/run/robot-control/steady_pose.sock", "--policy-directory", "/workspace/policy/steady_pose"]
  ```
  在线镜像通过 `--mount=type=bind,from=sdk-wheels,target=/sdk-wheels,ro` 安装 `rc-policy-sdk[host]==0.20.0`（相对离线环境多了 `posix-ipc`），构建时由 `./setup.sh` 自动准备 `RC_SDK_WHEELS`。
- **`compose.yaml`**：恰好包含一个 `policy` 服务，声明独立镜像名 `image: robot-control-compose-steady-pose:local`，`build.context: .` 且保留 `additional_contexts.sdk-wheels`。
- **`compose.dev.yaml`**：将 `target` 改为 `/workspace/policy/steady_pose`，与 `bundle.json` 中的 `image_policy_root` 一致。

---

## 4. 无设备离线检查（`static`、`direct` 与轻量测试）

在连接 Docker 或硬件之前，先用仓库自带的合同检查工具验证打包、隔离导入和基本行为。

### 4.1 准备环境并运行静态检查

在仓库外创建虚拟环境，普通安装 SDK 的测试依赖与来源包。以下命令在同一个 shell 中运行，后续步骤复用 `$POLICY_VENV`。`static` 检查 bundle、Compose 构建输入和 Python 入口声明，全程无需导入模型。

```bash
# 宿主机 shell（在仓库根目录执行）
POLICY_VENV=$(mktemp -d /tmp/rc-policy-dev.XXXXXX)
python3 -m venv "$POLICY_VENV"
"$POLICY_VENV/bin/python" -m pip install './packages/policy-sdk[test]' ./policy/steady_pose
"$POLICY_VENV/bin/python" scripts/release/check_policy.py --path policy/steady_pose --level static
```

预期输出：

```text
steady_pose: static pass
```

### 4.2 运行隔离的 `direct` 合同检查

`direct` 将来源复制到临时目录，再用 `python -I` 加载副本。如果副本缺少模块，测试应当能暴露这个问题。因此检查器会拒绝指向原仓库的导入路径，这也是上一步选择仓库外虚拟环境和普通安装的原因。

```bash
# 宿主机 shell
"$POLICY_VENV/bin/python" scripts/release/check_policy.py \
  --path policy/steady_pose \
  --level direct \
  --python "$POLICY_VENV/bin/python"
```

预期输出：

```text
steady_pose: direct pass
```

该检查会在隔离副本中运行 `tests/contract_case.py`（`chunk_size=3` + `expect_joints(3)`），通过 `OfflinePolicySession` 依次验证初始化、单步 `step` 输出有限 `3×14` 保持动作、`reset`、`resume` 与退出清理。

### 4.3 运行轻量单测与最小离线调用示例

接着运行随模板复制并更新的本地单测（包含 `test_direct_contract.py` 与 `test_callbacks.py`）：

```bash
# 宿主机 shell
"$POLICY_VENV/bin/python" -m pytest -q -c policy/steady_pose/pyproject.toml policy/steady_pose/tests
```

预期输出 `2 passed`。

修改 `policy/steady_pose/src/` 后，运行 `"$POLICY_VENV/bin/python" -m pip install --no-deps ./policy/steady_pose` 刷新离线脚本导入的已安装包。`direct` 每次都从新复制的来源目录加载代码。

也可以用一段最小 `OfflinePolicySession` 脚本快速检查给定实测 `qpos` 的输出：

```bash
# 宿主机 shell
"$POLICY_VENV/bin/python" - <<'PY'
from pathlib import Path
import numpy as np
from rc_steady_pose import SteadyPosePolicy
from rc_policy_sdk import PolicyImages
from rc_policy_sdk.offline import OfflinePolicySession

qpos = np.linspace(0.0, 1.3, 14)
config = {
    'schema_version': 3,
    'id': 'steady_pose',
    'execution': {'mode': 'sync', 'call_every_actions': 1, 'control_mode': 'qpos'},
    'params': {'chunk_size': 4},
    'hot_reloadable': ['params.chunk_size'],
}
images = PolicyImages.from_arrays(
    {'head': np.zeros((8, 12, 3), dtype=np.uint8)},
    timestamps={'head': 0.0},
)

with OfflinePolicySession(
    SteadyPosePolicy,
    config=config,
    source_id='steady_pose',
    policy_root=Path('policy/steady_pose'),
) as session:
    result = session.step(
        {'qpos': qpos},
        [],
        images,
        observation_id='frame-0001',
        consumed_actions=0,
        control_epoch=1,
    )
    print(result.chunk.actions.shape, result.control, np.allclose(result.chunk.actions, qpos))
PY
```

预期输出：

```text
(4, 14) None True
```

---

## 5. 在 Linux Docker `mock` 环境中上线运行

离线检查通过后，在**本地 Linux Docker 宿主**把 `steady_pose` 接入 RC 的 `mock` 闭环。

### 5.1 准备依赖、策略镜像与基础镜像

首次部署时，仓库默认模板 `configs/rc.mock.yaml.example` 的 `startup_policy` 为 `hold`。因此同时准备默认启动策略 `hold`、新策略 `steady_pose` 和 `mock` connector，并构建 `ipc-anchor` 与 `robot-control` 两个基础镜像：

```bash
# 宿主机 shell：首次安装 setup 锁定的 YAML 依赖（已装可跳过）
python3 -m pip install --require-hashes --only-binary=:all: -r requirements/setup.lock

# 宿主机 shell：准备 hold、steady_pose 与 mock connector，并自动生成缺失的 policy.yaml
./setup.sh --policies hold,steady_pose --connectors mock

# 宿主机 shell：首次构建两个基础镜像（已构建可跳过）
./scripts/compose.sh build ipc-anchor robot-control
```

### 5.2 启动 RC 并接入交互终端

基础 Compose 读取 `configs/rc.mock.yaml`。setup 会保留已有的本机配置，因此启动前应核对这个文件实际选用的 connector。默认配置使用 `robot.connector: body` 和 `connectors.body.source: mock`。如果使用 `robot.profile`，请检查所选 profile 文件的 `source` 为 `mock`，再启动本次联调。

```bash
# 宿主机 shell
./scripts/up.sh
./scripts/attach.sh
```

### 5.3 在 RC 终端中切换、恢复、观察并退出

以下为 **RC 终端（TUI）内命令**，请逐行输入：

```text
connector status
policy list
policy switch steady_pose
status
resume
pause
exit
```

各步预期效果：

1. 用 `connector status` 确认 `connected` 为 `true`，同时在 TUI 状态栏确认 `connector_source` 为 `mock`，再执行后续命令。
2. `policy list` 中应出现 `steady_pose`，状态为 `discovered`。
3. `policy switch steady_pose`：RC 等待旧组退出证明完成后拉起 `steady_pose` 容器并初始化；切换完成后**保持暂停状态**。
4. `status`：可确认当前运行实例为 `steady_pose`、处于暂停态且无运行错误。
5. 执行 `resume` 后，策略按 `call_every_actions` 的设置返回保持动作块，RC 按控制频率向 mock 提交目标。运行片刻后再看 `status`，设备确认完整发布的目标会使 `consumed` 增长。要验证配置热改，可以执行 `policy steady_pose config set params.chunk_size 20`。
6. `pause`：暂停策略执行（已提交目标会正常执行完毕）。
7. `exit` 请求 RC 有序退出。终端返回宿主机 shell 后执行下一步。

### 5.4 安全停止并清理容器

回到宿主机 shell，**始终使用 `./scripts/down.sh`** 停止部署，不要直接跑裸 `docker compose down`（动态策略容器运行在独立 Compose project 中，需由统一入口收取退出证明后再清理基础设施）：

```bash
# 宿主机 shell
./scripts/down.sh
```

---

## 6. 常见问题与下一步

### 常见问题速查

- **`policy list` 显示 `needs_config`（`policy.yaml has not been configured`）**：目录内只有 `policy.yaml.example`，缺少正式的本机 `policy.yaml`。在宿主机运行 `./setup.sh --policies steady_pose`（或 `./setup.sh --config-only`）自动补齐即可。
- **`check_policy.py --level direct` 报 `policy import outside isolated bundle`**：检查两件事——虚拟环境是否建在了仓库目录内，以及是否用了 `pip install -e`。改在仓库外新建 venv 并用普通 `pip install` 即可。
- **修改策略源码后如何加载新代码**：
  - **镜像模式（默认）**：宿主机执行 `./scripts/build.sh steady_pose`，再在 RC 终端运行 `policy switch steady_pose` 冷重建执行容器。
  - **开发期免反复重建镜像**：宿主机执行 `./setup.sh --policies steady_pose --policy-dev steady_pose` 并 `./scripts/up.sh` 重建基础服务，之后改完源码在 RC 终端运行 `policy switch steady_pose` 即可读取本机新代码；收尾切回纯镜像用 `./setup.sh --policies steady_pose --image-only`。
- **`static` 检查报错**：重点核对目录名、`bundle.json`、`policy.yaml.example`、`Dockerfile`、`compose.yaml` 与 `compose.dev.yaml` 中的来源名与路径是否完全一致。

### 下一步阅读

- 接入自己的模型时，在来源的镜像内锁定模型依赖，并让 `tests/contract_case.py` 验证该模型应当输出的动作。可以注入固定输出的后端，先验证观测预处理、动作转换与资源释放，再接入实际权重。见 [π0.5 的合同用例](../policy/pi05/tests/contract_case.py)。
- 完整接口、能力声明、`PolicyResult` 控制意图、自定义命令与帮助元数据：[策略作者规范](policy-authoring.md)
- 异步推理、表格输出、配置导出与主动暂停/完成请求等全特性参考：[example 策略说明](../policy/example/README.md)
- 裸类调用、替身注入与 Jupyter Notebook 调试：[直接调用、离线 Session 与 Notebook](policy-offline.md)
- 将策略放在仓库外目录管理、开发覆盖与版本化配置迁移：[外部策略、配置迁移与公开类清单](policy-sources.md)
- POSIX 共享内存借用检查（`--level ipc`）与分级验收边界：[测试与验收](testing.md)
