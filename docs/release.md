# 内部候选部署

核心 profile 包含 Linux RC、ipc-anchor、mock connector、example、hold、example 自链以及 policy/connector SDK wheels。每个候选的 manifest.json 记录实际架构、Python ABI、镜像内容 ID 和文件哈希。已验证的环境与尚待认证的组合见 [兼容性](compatibility.md)。候选仅供有授权的内部人员使用。

## 构建候选

在有 Docker BuildKit、本地 Docker daemon、Python 和 uv 或 pip 的构建机执行以下命令。输出目录必须是新目录。首次构建会取得锁定的基础镜像和依赖。

```sh
python3 scripts/release/build_release.py --profile core --output dist/release-candidate
```

复制整个 release-candidate 目录到相同 OS/架构的目标机。`images.tar` 可离线导入，`wheels` 包含项目自己的包。在独立 Python 环境安装 `rc-policy-sdk` core 时仅需要与目标 ABI 匹配的 NumPy；在线运行或 IPC 合同检查安装 `rc-policy-sdk[host]` 及安装 `rc-connector-sdk` 时还需要 `posix-ipc`。

构建完成只产生内部候选。发布验收需按[测试指南](testing.md#候选发布的验证)对同一份清单运行 `render --require-core`，核对核心镜像、开发覆盖、mock 控制与租约退出、example 自链、升级回滚五项。缺项、失败或跳过都会使该命令返回非零。

## 在空目录启动 mock

以下命令在已解包候选的父目录执行。为新部署选择独立目录。Docker 需使用本机 Unix socket。宿主以普通用户运行，并具备 Docker 权限。

```sh
cp -R release-candidate/deployment robot-demo
python3 -m venv robot-demo/.venv
robot-demo/.venv/bin/python -m pip install --require-hashes -r robot-demo/requirements/setup.lock
robot-demo/.venv/bin/python robot-demo/scripts/setup_project.py --config-only
robot-demo/.venv/bin/python robot-demo/scripts/release/upgrade.py --root robot-demo --plan --candidate release-candidate/manifest.json
robot-demo/.venv/bin/python robot-demo/scripts/release/upgrade.py --root robot-demo --apply --candidate release-candidate/manifest.json
```

默认使用 configs/rc.mock.yaml 并以暂停状态加载 hold。若已有其他部署占用回环 4000 端口，激活前在新目录的 .env 中设置空闲的 RC_MCP_PORT。状态可从回环 /health 读取。运行 attach.sh 后可在 TUI 中执行以下命令检查两个独立实例。

```text
policy help example
policy switch example_chain
policy example-0 example
policy example-1 example
```

`scripts/down.sh` 使用所有权账本清理动态容器、reader 和 anchor。保留部署自己的 state、outputs、configs 和 .setup 用于下次启动与恢复。回滚命令见 [升级与恢复](upgrade.md)。

## 策略开发

仓库开发模式用 `./setup.sh --policies example` 构建完整镜像，用 `./setup.sh --config-only --policy-dev example` 选择该来源的 compose.dev.yaml。整目录覆盖可使用 `${RC_HOST_POLICY_DIR}` 作为源，目标取 bundle.json 的 image_policy_root。局部覆盖将源和目标都指向同一个文件或 src 子目录。例如 example 的单文件覆盖为下列配置。

```yaml
services:
  policy:
    volumes:
      - type: bind
        source: ${RC_HOST_POLICY_DIR}/main.py
        target: /workspace/policy/example/main.py
        read_only: true
        bind: {create_host_path: false}
```

发行部署的内置来源是配置目录。要覆盖内置镜像，在该来源的 deployment.env 中将 RC_RELEASE_DEV_DIR 设为实际完整 bundle 的宿主绝对路径，再选择 --policy-dev。候选自带的完整业务目录在 bundles/<来源>/。可在该来源的 compose.dev.yaml 中缩小覆盖范围。

重新创建目标实例后执行新模块。使用 `--image-only` 清除来源开发覆盖，再冷加载可恢复镜像基线。同链中其他来源按其各自的配置运行。模型和 provider 配置按来源声明挂载。外部目录、bundle v2 / Policy API v2 要求与 16 来源公开类清单见 [外部策略与公开类](policy-sources.md)，类接口契约见 [策略作者规范](policy-authoring.md)，0.20.0 升级注意事项见 [0.20.0 迁移说明](releases/0.20.0.md)。
