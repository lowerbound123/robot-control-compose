# 直接调用、离线 Session 与 Notebook

这里的“离线”表示脱离 RC 宿主与 Docker 执行进程，在同一 Python 进程中直接运行策略的公开 `BasePolicy` 类。真实 MaaS／LLM 后端仍可能访问网络；完全无网络的测试必须显式注入替身后端。预录观测回放只验证给定输入上的策略行为，闭环任务成功率需要仿真或真实反馈。

## 执行方式选择

| 方式 | 适用场景 | 生命周期与校验职责 | 参考入口 |
| --- | --- | --- | --- |
| **在线部署（RC + Docker）** | 真机 / 仿真闭环控制、多策略原生链、TUI / MCP / WebUI 管理 | 由 RC 控制线程、生命周期线程和 Worker 容器完整管理 | [项目主页](../README.md#准备与运行)、[部署准备](setup.md) |
| **受管调用（`OfflinePolicySession`）** | Notebook 交互调试、离线回放、测试配置事务 / `command` / `reinitialize` | SDK 托管初始化、版本与结果校验、串行调用、暂停状态机及 `with` 清理 | 见下方 [受管调用](#受管调用) |
| **裸类直接调用** | 自定义评测脚本、极简单元测试、精细控制调用时序 | 调用方自行管理 `LocalPolicyServices`（context 绑定）、每轮 `PolicyCall`、并发边界与 `close()` | 见下方 [裸类调用](#裸类调用) |

公共生命周期、能力声明、动作校验与控制结果规则统一见 [策略作者规范](policy-authoring.md)；16 个内置来源的公开类导入路径与配置目录见 [外部策略与公开类清单](policy-sources.md#可安装的公开类)。

## 安装与环境

在目标策略自己的 Python 环境安装 `rc-policy-sdk==0.20.0` 和该来源包。SDK core 仅依赖 NumPy，不需要 socket、POSIX IPC、ROS、Docker、Worker 或模型框架。在线 host/worker 以及 `--level ipc` 合同检查另外安装 `rc-policy-sdk[host]`；运行合同脚本额外需要 `rc-policy-sdk[test]`。源码开发可使用：

```sh
python -m pip install -e packages/policy-sdk -e policy/hold
```

模型来源的运行依赖仍由其镜像／锁文件决定；Notebook 选择相应 kernel，不要求在一个环境内混装所有模型。`policy_root` 必须指向该来源的完整资源目录（包含 `policy.yaml.example`、模型配置模板等），包导入路径与资产路径分别管理。

## 裸类调用

下面以 `hold` 为例演示裸类调用：先创建代表单次 context 绑定的 `LocalPolicyServices`，构造轻量 `HoldPolicy` 对象并 `initialize`，每轮构造只读 `PolicyImages` 与不可变 `PolicyCall` 传入 `step`，最后在 `finally` 中按顺序关闭 Policy 对象与服务绑定。

```python
from pathlib import Path
import numpy as np
from rc_hold_policy import HoldPolicy
from rc_policy_sdk import PolicyCall, PolicyImages
from rc_policy_sdk.offline import LocalPolicyServices

config = {
    'schema_version': 3,
    'id': 'hold-offline',
    'execution': {'mode': 'sync', 'call_every_actions': 1, 'control_mode': 'qpos'},
    'params': {'chunk_size': 8},
    'hot_reloadable': [],
}
services = LocalPolicyServices(
    source_id='hold', instance_id='hold-offline',
    policy_root=Path('/path/to/policy/hold'),
)
policy = HoldPolicy()
try:
    policy.initialize(config, services=services)
    images = PolicyImages.from_arrays(
        {'head': np.zeros((480, 640, 3), dtype=np.uint8)},
        timestamps={'head': 0.0},
    )
    call = PolicyCall(
        observation_id='frame-0001', consumed_actions=0, control_epoch=1,
        config_version=1, context_id=services.identity.context_id,
    )
    result = policy.step({'qpos': np.zeros(14)}, [], images, call=call)
    assert result.chunk.actions.shape == (8, 14)
    assert result.control is None
finally:
    try:
        policy.close()
    finally:
        services.close()
```

裸调用者负责调用顺序、同一对象的并发规则、配置版本、输入借用与资源关闭。`initialize` 返回 `None`；模型及历史保存在 Policy 对象中，`services` 保存本次 context 绑定，`call` 提供每轮只读数据。默认图片经 `PolicyImages.from_arrays` 复制成只读快照，不受调用者随后修改原数组影响。`copy=False` 为高级借用方式，调用者必须保持源数据稳定。非空图片必须提供有限的采集时间；回放不能用当前回放时刻冒充采集时刻。

## 受管调用

同样的公开类可直接交给 `OfflinePolicySession`，与在线 Worker 共用纯 `PolicySession` 生命周期内核，不启动后台宿主进程：

```python
from rc_policy_sdk.offline import OfflinePolicySession

with OfflinePolicySession(
    HoldPolicy, config=config, source_id='hold',
    policy_root=Path('/path/to/policy/hold'),
) as session:
    result = session.step(
        {'qpos': np.zeros(14)}, [], images,
        observation_id='frame-0001', consumed_actions=0, control_epoch=1,
    )
    session.configure('params.chunk_size', '4')
    session.reset()
    session.resume()
```

session 深复制调用者的配置，创建服务与实例，检查类、返回值和版本，默认串行调用并负责 with 退出清理。支持 `step`、`observe`、`monitor`、`configure`、`command`、`execute`、`export_config`、`reset`、`resume`、`reinitialize` 和 `close`；调用 `observe` 时，session 会先检查策略是否订阅观测。拒绝该请求不会推进消费计数，后续 `step` 仍可继续。若策略声明配置导出能力，session 在初始化和提交配置时校验导出投影。`export_config()` 返回已提交投影的副本；没有投影时返回 `None`。提交后的导出失败会使 session 进入 `FAILED`。

`command(name, *args)` 按 YAML manifest 的声明执行成员方法；`execute(line)` 解析相同的命令参数。普通结果是校验后的 detached JSON；返回 TableOutput 的命令保留其展示信息，配置 effect 仅消费其中的业务 result。普通命令和普通配置提交保持原暂停状态。冷重载 effect 在 handler 执行前报 `UnsupportedCapabilityError`。

| 操作 | 后续受管 step |
| --- | --- |
| 首次初始化成功 | 可以调用 |
| 普通 configure／update_config／无生命周期 effect 命令 | 保持原状态 |
| reset 或 configure 请求 reset | 暂停，需 resume |
| `reinitialize` 或对应配置／命令 effect | 销毁旧对象与旧绑定，创建新 Policy 对象与新 context 绑定，保持暂停，需 `resume` |
| 返回 PauseRequest／FinishRequest | 暂停，需 resume |
| resume 成功 | 可以调用 |
| 候选被拒／不支持的冷重载命令 | 状态不变 |
| 已改变活动状态后的配置、初始化或清理失败 | FAILED，创建新 session 才能恢复 |
| close | 永久关闭 |

`result.control` 非空时动作仅供检查，不应作为普通可执行目标；在离线受管模式下，session 收到 `PauseRequest` / `FinishRequest` 后立即置为暂停，不会自动将预测动作视为设备已执行，也不模拟 RC 控制周期。

## 序列、服务和替身

每轮由调用者提供剩余动作、`observation_id`、`consumed_actions` 和 `control_epoch`。同一 epoch 内的 `consumed_actions` 不能倒退；`reset` / `resume` 不猜测设备已执行量，计数归零时必须切换新的 `control_epoch`。普通配置提交递增 `config_version`，`reinitialize` 生成新的 `context_id`。显式传入旧版本或旧 `context_id` 会被拒绝。

可以传入工厂，如 `lambda: Pi05Policy(backend_factory=fake_factory)`。工厂必须每次返回新的轻量对象；不要返回单例或提前初始化的对象。各来源构造参数的依赖注入签名见对应来源 README 及 `tests/contract_case.py`、`tests/test_direct_contract.py`。

本地 `services.globals` 提供真正的版本/CAS 和 JSON 校验，snapshot 与事件记录都是副本。多个 session 默认互不共享；显式传入同一个 `InMemoryGlobalState` 才共享全局数据。`services.events.records` 与 `services.logs.records` 可用于断言。后台事件使用当前有效 context 绑定和已提交版本，旧服务在 `close` 后拒绝操作。

本地默认不支持外部 POSIX reader；通过替身 lease service 的业务测试不能算真实租约证明。真实共享图像、reader ACK、断连、视图泄漏在 IPC 层独立检查。

## 定向合同检查

每个可执行来源提供自己的可注入合同 fixture。`--level static` 仅检查 bundle 与 AST，不导入业务代码；`--level direct` 将来源复制到仓库外，用隔离解释器（`python -I`）运行；`--level ipc` 在相同业务断言之外实际映射 POSIX 共享图片：

```sh
python3 scripts/release/check_policy.py --path policy/hold --level direct --python /path/to/env/bin/python
python3 scripts/release/check_policy.py --path policy/example --level ipc --python /path/to/host-env/bin/python
```

解释器需安装 `rc-policy-sdk[test]`（`ipc` 路径还需 `rc-policy-sdk[host]`）及该来源必要依赖。直接合同不依赖 `ImagePool`；IPC 路径需要允许创建 POSIX 共享内存的环境。报告保存到本机 `dist/verification/`。

复用 `rc_policy_sdk.testing_direct` 的来源需先安装包含该模块的本次 SDK wheel。要单独验证来源的直接调用序列，可在该来源的独立副本根目录运行 `PYTHONPATH="$PWD/src:$PWD/vendor" python3 -m pytest --confcutdir="$PWD" -q tests/test_direct_contract.py`。此步骤和 IPC 各自保留结果。

Notebook 中卡住的 GPU／网络线程只能合作式停止。需要硬超时的评测应在独立子进程中执行同一个公开类，并由外层结束进程、标记失败；进程内 session 不提供强杀线程保证。
