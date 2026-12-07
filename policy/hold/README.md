# hold

按当前 14 维 qpos 生成绝对保持动作。每个实例独立初始化，关闭时由 RC 收取退出证明。

## 独立构建与离线回调

本目录构建的镜像包含策略代码和已安装的 `rc-policy-sdk==0.19.0`。本策略无需模型权重。

在本目录运行以下命令，`RC_SDK_WHEELS` 指向发行包的 SDK wheel 目录。

```sh
export RC_HOST_POLICY_DIR="$PWD"
export RC_SDK_WHEELS=/path/to/release/wheels
docker compose build policy
```

RC 按实例启动与关闭策略。开发时在 setup 加入 `--policy-dev hold` 可启用整目录覆盖。也可将覆盖文件中的 bind 改为所需的模块或子目录。单文件 bind 经宿主侧原子替换后，需重建该实例才能读取新 inode。

在已安装该版本 SDK 的 test extra 与本策略测试依赖的环境中，从独立目录执行 `python -m pytest -q tests`。这些用例使用离线测试输入。
