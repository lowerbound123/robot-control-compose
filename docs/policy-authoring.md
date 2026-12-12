# 策略作者规范

RC 与 Policy SDK `0.20.0` 使用 **Policy Python API v2** 与 **bundle v2**。每个可执行来源提供一个可安装的 `BasePolicy` 子类，在线 Worker、受管离线 Session、普通脚本和 Notebook 使用同一公开类。旧四函数入口、导出的单例和 bundle v1 均拒绝加载。配置继续使用 schema 3，wire 与图像协议不变。

- **按目标跳转**：最小完整实现见 [hold](../policy/hold/README.md)；服务、观测、命令及控制结果示例见 [example](../policy/example/README.md)；裸类调用与受管 Session 见 [离线执行与 Notebook](policy-offline.md)；旧接口迁移对照见 [0.20.0 迁移说明](releases/0.20.0.md)；16 个内置来源的公开类清单见 [外部策略与公开类](policy-sources.md#可安装的公开类)。

## 核心概念与术语

为避免用模糊的“上下文”同时指代不同对象，本规范和各来源文档统一区分以下概念：

| 术语 | 含义 |
| --- | --- |
| **来源（`source_id`）** | 策略目录名与来源包身份（如 `hold`、`a2_maas`）；决定镜像、模板和代码来源。 |
| **运行实例（`instance_id`）** | 运行组中的一个成员（如单例 `hold` 或链中重复成员 `example-0`、`example-1`）；命令、监控、配置保存与退出证明均按实例区分。 |
| **Policy 对象** | 公开 `BasePolicy` 子类的单个实例；由它自身持有模型句柄、队列、历史等业务状态，`initialize` 返回 `None`。 |
| **执行进程** | 在线部署时承载单个运行实例的独立 worker 进程与容器；`reinitialize` 保留该进程和已导入模块，冷重载（`reload_policy` / `reload_all_policy`）重建容器与进程。 |
| **context 绑定（`PolicyServices` / `context_id`）** | 单次 `initialize` 至 `close` 周期内绑定到该 Policy 对象的长期服务集合（含 `identity`、`policy_root`、`globals`、`events`、`logs`、`image_leases`）；`close` 后失效，`reinitialize` 创建新绑定与新 `context_id`。 |
| **每轮调用数据（`PolicyCall`）** | 每次 `step` / `observe` 传入的不可变元数据（`observation_id`、`consumed_actions`、`control_epoch`、`config_version`、`context_id`、`action_stats`、`defer_action_transition`）。 |

## 来源包、路径与版本

```text
policy/<source>/
  pyproject.toml
  main.py
  bundle.json
  policy.yaml.example
  compose.yaml
  compose.dev.yaml
  src/<owned_package>/
    __init__.py
    policy.py
  tests/
    contract_case.py
    test_direct_contract.py
```

目录名是来源身份；运行实例另有唯一 `instance_id`。`main.py` 只导出包中的同一类，例如 `from rc_hold_policy import HoldPolicy as Policy`。不得创建全局 Policy 单例、加载模型或重新导出旧四函数入口。

bundle 声明 `bundle_version: 2`、`entry_file: "main.py"`、`entry_class: "Policy"`、`policy_api_version: 2`、`sdk_requirement: ">=0.20.0,<0.21"`。`config_schema_version` 继续独立描述该来源的配置数据迁移。静态发现、帮助和目录检查不导入模型；类继承、方法签名及能力在执行环境内检查。

SDK core 仅依赖 NumPy；在线环境安装 `rc-policy-sdk[host]`，增加 POSIX IPC 支持。来源包不依赖 RC、TUI 或其他来源的私有模块；模型依赖继续由各来源环境锁定。完整 bundle 可以包含 `vendor/`、配置模板和资源元数据。权重与私有配置独立挂载。

所有相对资源路径从 `services.policy_root` 解析，不能从当前工作目录或源码的 `parents[n]` 猜测。模型配置文件内部的相对权重、分词器路径按该来源的配置合同解释。

## 生命周期与能力

```python
from rc_policy_sdk import BasePolicy, PolicyCapabilities

class MyPolicy(BasePolicy):
    capabilities = PolicyCapabilities(configure=True)

    def __init__(self, *, backend_factory=None):
        self.backend_factory = backend_factory
        self.backend = None

    def initialize(self, config, *, services):
        super().initialize(config, services=services)
        # 分配资源后立即记录到 self，失败时 close 仍能清理。

    def step(self, state, action_chunk, images, *, call):
        return self.make_result([state['qpos']])

    def configure(self, candidate, key, raw_value, callback):
        raise ValueError(f'unsupported configuration key: {key}')

    def close(self):
        if self.backend is not None:
            backend, self.backend = self.backend, None
            backend.close()
        super().close()
```

构造器必须可无参数调用，只保存轻量字段或注入依赖，不联网、不加载模型、不开线程。`initialize` 调用基类并返回 `None`；`self.policy_config` 保存 SDK 持有的活动配置引用，`self.services` 保存当前绑定。业务状态由对象自身持有，不能返回独立 context。

在线 worker、受管离线 session 和 SDK 组合链的实际执行对象可通过 `self.get_initialization_cache()` 在启动预检与初始化之间复用已解析的数据。字典只属于本次启动的这个对象，成功或失败后 SDK 都会清空它。独立预检和运行中的配置校验得到 `None`，应按当前输入重新校验。

`reset()` 清理任务状态但保留资源；`resume()` 默认调用 reset。`close()` 必须幂等并能处理未完成初始化的对象。session 在初始化前持有对象，初始化失败也会调用一次 close。已关闭对象不能再初始化；重初始化创建新对象，保留原执行进程和已导入模块。

`PolicyCapabilities` 的 `observe`、`monitor`、`configure`、`export_config`、`resume` 默认关闭。声明的 hook 必须是符合签名的普通同步实例方法，不接受 coroutine、generator、async generator 或把基类拒绝实现当成能力。策略能力与运行环境的服务能力彼此独立。

| Hook | 合同 |
| --- | --- |
| `validate_config(candidate, *, policy_root)` | NEW 状态即可调用，无模型、网络、线程或活动状态修改；返回 None |
| `wants_observations()` | 初始化后返回 bool；只有声明 observe 能力才订阅 |
| `observe(state, images, *, call)` | 只观察，返回 None；不能提交控制结果 |
| `monitor()` | 有界、脱离共享状态的标量 dict；无模型、图像或网络调用 |
| `configure(candidate, key, raw_value, callback)` | 仅编辑隔离候选，登记后续生命周期意图 |
| `export_config(config_snapshot)` | 返回可保存投影，不写文件、不执行推理 |

在线 Worker 保留 step 串行、单独 observe/monitor worker 和命令线程池；策略自行用小范围锁保护共享业务状态。生命周期操作先关闭入口并等待屏障。UI 不执行推理、socket 或生命周期工作。

## 每轮输入与完整结果

`PolicyCall` 是每轮新建的只读对象，包含 `observation_id`、`consumed_actions`、`control_epoch`、`config_version`、`context_id`、`action_stats`、`defer_action_transition` 及可选 `performance`。嵌套元数据会复制并冻结。`consumed_actions` 表示设备已完整发布并消费的动作量，不能用推理次数代替；`config_version` 和 `context_id` 必须匹配当前 context 绑定。

`step` 必须返回 `PolicyResult(chunk, control=None)`。`self.make_result(raw_actions, control=None)` 按活动 `control_mode` 校验、复制并冻结动作。裸数组仍可作为内部算法结果，但不能作为公开 `step` 的完整返回值。动作继续要求非空、有限、`T×14`，模式为 `qpos`、`epos` 或逐帧 `mixed`。

```python
from rc_policy_sdk import PauseRequest, FinishRequest

# 在 step 中返回；不要从后台线程、命令或 observe 直接控制 RC。
result = self.make_result(actions, PauseRequest('等待检查'))
result = self.make_result(actions, FinishRequest('任务已完成', outcome='completed'))
result = self.make_result(actions, FinishRequest('无法继续', outcome='terminated'))
```

动作与控制意图的**请求—验证—提交**边界如下：

1. **谁请求**：Policy 只能在 `step` 的返回值中提出动作块与 `PauseRequest` / `FinishRequest`；后台线程可记录待处理意图，等待后续 `step` 返回，不能从后台线程、命令或 `observe` 直接控制 RC。
2. **谁验证**：SDK 的 `PolicySession` 与 `validate_result` 校验返回值类型为 `PolicyResult`、动作形状（`T×14`）、数值有限性、坐标模式以及 `defer_action_transition` 权限；组合链内每个环节都逐段校验。
3. **何时提交**：
   - **在线模式**：整条链所有环节成功返回、完成动作校验并释放图像后，才交由 RC 控制线程按控制周期提交；带 `PauseRequest` / `FinishRequest` 的该轮动作不发送给设备。设备返回完整发布确认后，RC 才消费该目标并增加 `consumed_actions`。
   - **离线模式**：`OfflinePolicySession` 保留预测动作供检查，但在 `result.control` 非空时会自动标记为暂停，调用方不得将该轮动作当作普通可执行结果。

公开类接受列表、`mixed` 映射与 `ActionChunk` 输入。透传时保留 `modes`、`clipped` 和有效 `transition`。裁剪标记随目标消费，只有完整设备发布确认才增加统计。`call.action_stats` 按运行实例提供数据，不能把不同 context 绑定的计数混合。

`call.defer_action_transition` 只在调用方支持安全动作安装融合时启用。原生链和 SDK 组合链只向最后一环节传递该权限。普通离线 session 固定为 `False`；高级裸调用者自行承担安装语义。

## 服务、事件与图像

`PolicyServices` 按 context 绑定，含 `identity`、`policy_root`、`globals`、`events.emit`、`logs.log_table` 与 `image_leases`。策略不访问 channel、socket、worker 或 wire 握手字段。

全局状态支持 detached snapshot、JSON 校验及 CAS，见 [全局共享状态](global-state.md)。事件和表格可在后台线程及 close 期间使用；一次 step 返回不会撤销服务。事件 envelope 使用当前绑定与已提交版本，请求发起时的观测／版本放入事件 document。close 完成后旧绑定失效，重初始化创建新绑定。

`PolicyImages` 是相机名到只读 NumPy 数组的 mapping；`images.metadata[name]` 提供 timestamp、shape、dtype。普通数组使用 `PolicyImages.from_arrays(frames, timestamps=...)`，默认复制为 owned snapshot，必须提供有限的采集时间。在线 adapter 借用只读 POSIX 映射，不增加整帧复制。需要跨回调保存的图片必须显式复制。

外部 reader 通过 `services.image_leases` 获取共享描述符并登记 retain/release。普通本地服务不支持这项能力，开启 `reader_url` 会在联网前失败。租约只有明确释放 ACK 或旧执行进程树退出证明才可回收，断连不等于释放；普通数组合同通过不能替代 IPC 泄漏检查。

## 配置事务、命令与导出

`configure` 接收设置项和原始文本，由来源解析；SDK 仅允许修改 params/execution。`callback('reset')` 或 `callback('reinitialize')` 只登记意图，hook 返回后 callback 失效。候选拒绝不改变活动对象；普通 apply 原位更新已有 dict/list，随后两端确认新版本。改变 control_mode 或命令 worker 数必须重新初始化。提交或初始化发生不确定失败时只能冷重试该实例。

重初始化先验证候选、暂停并收齐读者／回调屏障，再 close 旧对象；清空命令 handlers、monitor callback 和其他绑定引用，撤销旧 services 并丢弃旧实例。新 initialize 开始前旧实例应可回收。成功后保持暂停，等待明确 resume。

YAML 中的 `tui_commands`、args、help、effect 保留，handler 指向实例成员方法，调用形式为 `method(*args)`。只暴露 manifest 声明的方法，禁止私有属性和生命周期核心方法。`update_config` 命令只能修改 `hot_reloadable` 中已有的 `params` 叶字段。`reinitialize_policy` 命令可返回空补丁，或修改已有的 `params` 冷字段。命令补丁校验失败时，旧实例和配置版本保持有效。

```yaml
tui_commands:
  set-message:
    handler: set_message
    args: [str]
    effect: update_config
```

```python
def set_message(self, message):
    return {'params.message': message}
```

离线 session 支持普通命令、update_config 与 reinitialize_policy。reload_policy/reload_all_policy 在调用 handler 前抛 `UnsupportedCapabilityError`，不改变配置、实例或暂停状态。硬冷启动测试请显式使用新解释器，不把冷重载替换为同进程重初始化。

可选导出返回 `{'policy': manifest_projection, 'settings': display_fields, 'files': [{'path': 'model.json', 'data': model_snapshot}]}`。SDK 验证保存投影，RC 缓存供 config show/save 使用；离线 `export_config()` 返回同样投影，不自动写用户文件。保存来源配置必须指定确切实例。

## 表格输出

```python
from rc_policy_sdk import Table, TableOutput

def table_stats(self):
    snapshot = self.monitor()
    return TableOutput(result=snapshot, tables=[
        Table(title='状态', columns=['实例', '次数'],
              rows=[[self.policy_config['id'], snapshot['calls']]])
    ])
```

TableOutput 的 result 是业务数据，tables 是展示信息。命令 effect 只使用业务 result；离线命令返回经过校验和复制的 TableOutput。普通 JSON 命令结果也须有限且可序列化，不接受对象或重复编码键。

主动表格日志调用 `self.services.logs.log_table(output, level='info')`，可在 initialize 就绪前或后续回调中使用。线上为有界尽力日志通道，返回值表示本地入队情况；队列满不改变策略行为。离线收集器提供 `services.logs.records`、`services.events.records` 供断言，不导入 UI。

## 链与验收边界

原生 chain 使用 `{'schema_version': 3, 'kind': 'chain', 'policies': ['a', 'b', 'a']}`，展开为 `a-0 → b → a-1`；每个出现位置独占容器、host、执行进程和对象。来源目录与镜像可共享，运行身份、命令与退出证明不能合并。

SDK `PolicyChain([ClassA, ClassB])` 在同进程组合独立类／工厂，每个工厂须返回新的轻量对象。NEW 阶段构造临时对象验证全部配置；实际实例也全部验证通过后才开始初始化。READY 阶段先在全部旧子实例上验证候选，再允许释放。某环节初始化失败时逆序关闭已开始初始化的对象。

每个环节获得独立 call 副本，前一 `result.chunk` 成为下一环节输入。pause 优先；无 pause 时保留最早 finish，但后续环节仍必须成功。后续异常、非法动作、失效绑定或图像未释放使整轮失败。

用 `python3 scripts/release/check_policy.py --path <来源> --level direct --python <环境解释器>` 在仓库外隔离验证同一公开类（`--level static` 仅做静态 bundle 与 AST 检查，不导入业务代码）；`--level ipc` 单独验证 POSIX 共享内存借用，需安装 `rc-policy-sdk[host]`。普通脚本、真实模型、IPC、Docker、ROS 与硬件分开记录。默认仅运行本次改动的定向检查；完整矩阵需本轮明确授权，见 [测试指南](testing.md)。

来源需要复用直接调用断言时，可在自己的 `tests/test_direct_contract.py` 中继承 `rc_policy_sdk.testing_direct.DirectPolicyChecks` 或 `ChunkPolicyChecks`，设置类属性 `root` 指向来源根目录。前者检查独立实例、初始化失败和裁剪标记，后者检查连续动作块、后端关闭和配置预检。按实际能力选用，机型专属断言和 `tests/contract_case.py` 继续归来源维护。参见 [A2 MaaS](../policy/a2_maas/tests/test_direct_contract.py) 与 [Pi05](../policy/pi05/tests/test_direct_contract.py)。这些辅助类仅用于测试。

## 静态帮助元数据（0.17）

简短说明继续使用 `help: 字符串`。policy 顶层（包括原生 chain）、每条 `tui_commands` 和 `config_hints` 都可声明可选的 `help_details`，用于分组、长说明、执行影响和示例：

```yaml
help: 设置任务消息
help_details:
  group: 任务设置
  description: 修改当前实例的任务消息，保留执行进程。
  sections:
    - title: 执行影响
      body: 配置提交成功后生效，不重置统计。
  examples:
    - title: 设置中文消息
      command: 'policy <实例> set-message "整理桌面"'
```

所有字段均可省略，但出现时必须符合下表；`sections`/`examples` 每项的两个字段必须完整。未知字段、错误类型、控制字符和超限内容在加载 manifest 时拒绝。文字中的方括号、引号与 JSON 原样显示，不作为 Rich 标记、表达式、回调或模板执行。

| 字段 | 类型与限制 |
| --- | --- |
| `group` | 普通文本，最多 128 字符 |
| `description` | 普通文本，最多 16384 字符 |
| `sections` | 最多 32 项；每项 `title` 最多 256 字符、`body` 最多 16384 字符 |
| `examples` | 最多 64 项；每项 `title` 最多 256 字符、`command` 最多 4096 字符 |

单份 `help_details` 的 JSON 文本总长度最多 131072 字符。仅允许换行与制表符作为文本控制符，不接受 ANSI 转义。`<实例>` 是唯一会替换的占位符：RC 只在已加载的确切实例帮助中替换它。未加载来源保留 `<实例>` 并显示说明；重复来源按 example-0、example-1 等实例分别呈现。其他 `${...}`、花括号与尖括号文本不插值。帮助不会插入实时配置值、环境变量或密钥。

参数说明从现有 `args` 和 `config_hints.settings` 生成；`help_details` 只丰富展示，不能成为业务校验，也不会改变 `configure(self, candidate, key, raw_value, callback)` 接收原始文本的语义。这些声明是冷元数据，普通配置提交不能修改，正常执行组重建时才加载新的声明。

`help` 显示分组总览，`help config rc set` 等完整 token 路径显示详情；`policy help [来源或实例] [命令]` 查询静态 manifest，永不导入或启动未运行模型；命令位置填写 `config` 可只查看配置说明。原生 chain 也显示简介、成员顺序及各成员声明；未加载链显示计划实例身份，仍保留示例占位符。完整的三处声明见 `policy/example/policy.yaml.example`。

所有帮助入口共用 JSON 可序列化的 `HelpDocument`（`schema_version: 1`），包括标题、摘要、用法、章节、命令目录、参数和示例。日志 `message` 保存完整纯文本，并附 `help_document` 供 TUI 排版；headless 和文件不含 ANSI。HTTP MCP 的 `content.text` 是同一可读文本，`structured_content` 保留原能力字段并附 `help_document`。普通状态与操作回执仍使用结构化 JSON；文本批次中的帮助不改变批次回执结构。

## 参数提示与路径补全（0.15）

schema 3 的 `tui_commands.args` 兼容 `[str, int]`，也允许每个参数使用对象声明。提示在加载清单时读取，不导入模型，不执行自定义补全函数。

```yaml
tui_commands:
  switch-model:
    handler: switch_model
    help: 切换模型配置
    args:
      - name: config_path
        type: path
        help: 选择模型配置文件
        root: .
        kind: file
        suffixes: [.json]
    effect: reload_policy

config_hints:
  help: 修改当前实例配置
  settings:
    params.task:
      type: str
      help: 任务描述
    execution.mode:
      type: enum
      choices: [sync, async]
      help: 推理调度模式
    params.model_config_path:
      type: path
      root: .
      kind: file
      suffixes: [.json]
      help: 模型配置文件
```

| 字段 | 含义 |
| --- | --- |
| `name` | 参数显示名称，省略时按类型或设置项名称生成 |
| `type` | `str`、`int`、`float`、`bool`、`enum`、`path` 或 `json` |
| `help` | 参数说明 |
| `choices` | 候选值，保留声明顺序；enum 必须提供非空列表 |
| `root` | 路径列举根目录，默认 `.`；只用于 path |
| `kind` | `file`、`directory` 或 `any`，默认 `any` |
| `suffixes` | 文件后缀列表；目录始终保留以便继续导航 |

`str/int/float/bool` 的执行转换保持不变，`enum/path/json` 作为字符串传给 handler，业务验证由策略完成。MCP 能力查询保留基础 `args` 类型列表，同时提供 `parameters` 完整声明及 `config_hints`。例如 path 参数的基础类型仍为 `str`。

`config_hints.settings` 的键是 `policy <实例> config set` 的设置项候选；键不能为空或含空白，但不要求点路径语法。选中设置项后提供对应值提示。未知项和类型不符只显示提示，不阻止设置；`configure(self, candidate, key, raw_value, callback)` 继续收到未经提示系统转换的 key 和原始 value。声明属于冷元数据，修改后通过正常运行组重建加载。

policy 相对 root 以来源目录为基准，绝对 root 是容器内路径。相对候选带 root 前缀，绝对候选保持绝对路径，handler 沿用原路径解释方式。补全只列目录项名称和类型，不读取文件内容；根目录外的 `..` 与符号链接不提供候选，手动输入仍由 handler 校验。文件名含空格、中文、引号或反斜杠时，TUI 按当前位置的引用形式插入。

只读查询由目标 host 独立后台任务处理，不经过执行 worker，也不占用推理、暂停和退出流程。输入防抖 100 ms，查询期限与缓存均为 1 秒，最多 200 项；每个实例一个在途请求和最新待查请求。查询绑定实例和 host 身份，旧输入或旧实例回包丢弃。无法查询时只显示说明，不自动启动或重建容器。
