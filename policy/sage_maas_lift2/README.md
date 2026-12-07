# 百工 A2 · LIFT2

使用 LIFT2 对应的 A2 路由，在本目录的私有 `model.json` 填写网关、路由 ID、已注册的机器人 ID 和 Key。运行 `./setup.sh --policies sage_maas_lift2` 准备客户端镜像，然后在 TUI 输入 `policy switch sage_maas_lift2`。

要改用另一份 LIFT2 配置，在 TUI 输入 `policy sage_maas_lift2 switch-model profiles/alternate.json`。相对路径从本来源目录解析，切换成功后保持暂停。可用 `policy sage_maas_lift2 config save` 保存选中的路径。

本来源握手声明 `arx_lift2`。模型卡单列夹爪时，左右开度分别映射到本机的合、开位置，模板默认 0 和 4.9。合并 14 列路由使用模型卡约定的原生坐标。补块、异步回包融合、切换任务和现场参数详见[百工 A2 策略说明](../sage_maas/README.md)。

## 独立构建与直接调用

- **公开类与能力**：`from rc_sage_maas_lift2 import SagePolicy`（`main.py` 导出 `Policy`，两者为同一类）；来源包 `0.2.0`，`bundle_version: 2`，声明 `PolicyCapabilities(observe=True, monitor=True, configure=True, resume=True)`。
- **构造与注入**：`SagePolicy(*, backend_factory=None)`；构造器只记录依赖注入，网关连接与会话在 `initialize(config, *, services)` 中建立，结束时调用幂等的 `close()`。默认后端仍会访问配置的百工网关；完全无网络测试须通过 `backend_factory` 注入替身。
- **`policy_root` 与所需图片**：相对 `params.model_config_path` 从 `services.policy_root` 解析；每轮 `step()` 需要三路只读 RGB 图像键 `head`、`left_wrist`、`right_wrist`（按协议映射为 `front`、`wrist_left`、`wrist_right`，历史采样由 `observe()` 按采集时间完成，所有非空图片须附有限采集时间）及 14 维 `state["qpos"]`，仅支持 `execution.control_mode: qpos`。
- **控制结果**：普通预测返回 `PolicyResult(chunk, control=None)`；收到网关 `stop` 时返回 `PolicyResult(chunk, control=FinishRequest(message, outcome="terminated"))`。
- **测试边界**：在已安装 `rc-policy-sdk[test]==0.20.0` 与本策略依赖的环境中，从本目录执行 `python -m pytest -q tests/test_direct_contract.py tests/test_callbacks.py`，或用 `python3 scripts/release/check_policy.py --path policy/sage_maas_lift2 --level direct --python <env_python>` 做仓库外隔离检查。定向用例使用普通 NumPy 图像与替身后端；真实百工网关、模型效果及 IPC 租约须另行验收。公共生命周期与离线 `OfflinePolicySession` 用法见 [策略作者规范](../../docs/policy-authoring.md) 与 [离线执行与 Notebook](../../docs/policy-offline.md)。

本目录构建的在线镜像包含策略包与 `rc-policy-sdk[host]==0.20.0`。运行资源及外部服务见 `bundle.json` 的 `assets` 和本目录的 Compose 声明。在本目录运行以下命令（`RC_SDK_WHEELS` 指向发行包的 SDK wheel 目录）：

```sh
export RC_HOST_POLICY_DIR="$PWD"
export RC_SDK_WHEELS=/path/to/release/wheels
docker compose build policy
```

RC 按运行实例启动与关闭策略。开发时在 setup 加入 `--policy-dev sage_maas_lift2` 可启用整目录源码覆盖；也可将覆盖文件中的 bind 改为所需的模块或子目录。单文件 bind 经宿主侧原子替换后，需重建该运行实例才能读取新 inode。
