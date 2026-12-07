# hold

按当前 14 维 `qpos` 生成绝对保持动作，是最小的 Policy API v2 参考实现。每个运行实例独立初始化，关闭时由 RC 收取退出证明。

## 公开类与离线调用

- **公开类**：`from rc_hold_policy import HoldPolicy`（`main.py` 导出 `Policy`，两者为同一类）；来源包版本 `0.2.0`，`bundle_version: 2`。
- **能力与构造**：`PolicyCapabilities(configure=True)`；无参轻量构造，无需额外注入参数。
- **`policy_root` 与所需图片**：无外部资源路径依赖，不读取图像（传入空 `PolicyImages` 或任意只读图像均可）；仅读取 `state["qpos"]`（14 维），且仅支持 `execution.control_mode: qpos`。
- **控制结果**：`step` 始终返回 `PolicyResult(chunk, control=None)`，不发出 `PauseRequest` / `FinishRequest`。
- **测试边界**：仓库外隔离检查运行 `python3 scripts/release/check_policy.py --path policy/hold --level direct --python <env_python>`；`--level ipc` 另需 `rc-policy-sdk[host]`。公共契约与完整裸类 / `OfflinePolicySession` 示例见 [策略作者规范](../../docs/policy-authoring.md) 与 [离线执行与 Notebook](../../docs/policy-offline.md)。

## 独立构建与离线合同

本目录构建的在线镜像包含策略包与 `rc-policy-sdk[host]==0.20.0`，无需模型权重。在本目录运行以下命令（`RC_SDK_WHEELS` 指向发行包的 SDK wheel 目录）：

```sh
export RC_HOST_POLICY_DIR="$PWD"
export RC_SDK_WHEELS=/path/to/release/wheels
docker compose build policy
```

RC 按运行实例启动与关闭策略容器。开发时在 setup 加入 `--policy-dev hold` 可启用整目录源码覆盖；也可将覆盖文件中的 bind 改为所需的模块或子目录。单文件 bind 经宿主侧原子替换后，需重建该运行实例才能读取新 inode。

在已安装 `rc-policy-sdk[test]==0.20.0` 与本策略包的环境中，从本目录执行 `python -m pytest -q tests` 运行离线合同测试（不依赖真实设备、RC 或 Docker）。
