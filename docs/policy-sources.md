# 外部策略、配置迁移与公开类清单

本文涵盖两类任务：
- **接入外部策略目录、按来源启用源码覆盖与执行版本化配置迁移**（在线部署）；
- **查找全部 18 个内置来源的可安装公开类、目录与文档**（离线调用 / Notebook / 自定义开发，配合 [离线执行指南](policy-offline.md) 与 [策略作者规范](policy-authoring.md)）。

## 注册外部策略目录

RC、策略容器和 IPC anchor 使用同一 Docker daemon。宿主上的策略目录可以位于项目之外。目录名必须与来源 ID（`source_id`）一致，内置目录内已有同名来源时，setup 会报告冲突。

以下示例使用已复制到 `/opt/robot-policies/external_example` 的完整策略。该目录中的 `bundle.json` 应声明 `external_example`，`compose.yaml` 应能单独构建或拉取镜像。

```sh
./setup.sh --policy-source external_example=/opt/robot-policies/external_example --policies external_example
```

也可以在实际使用的 RC YAML 中登记。保存后重新运行 setup，并按正常停止流程重建 RC，使新增目录挂载生效。

```yaml
policy_sources:
  external_example: /opt/robot-policies/external_example
```

setup 把宿主目录映射到 RC 内的 `/workspace/policy-sources/external_example`。发现、帮助、chain 成员解析与实例保存都使用该映射。显式注册路径有空格时，将整个 `SOURCE=PATH` 参数加引号。使用 `--policy-source` 时列出本次要保留的所有 CLI 注册项，省略此选项会沿用上次设置。用 `--clear-policy-sources` 清除 CLI 注册。YAML 中的来源由该配置管理。

## 按来源启用开发覆盖

```sh
./setup.sh --policies external_example --policy-dev external_example
```

该来源同时加载 `compose.yaml` 和 `compose.dev.yaml`。其他成员可继续从完整镜像读取代码。开发文件可以把 `${RC_HOST_POLICY_DIR}` 整目录只读映射到 `bundle.image_policy_root`，也可以只映射 `main.py` 或一个业务包。模型、缓存与 provider 文件通过来源自己的 Compose 声明。镜像内的 SDK 从 wheel 安装。本版要求 bundle v2、Policy API v2 和兼容 SDK；旧四函数代码须先迁移，不能作为兼容入口运行。

全部切回镜像基线时使用 `--image-only`。变更 profile 后重新创建 RC 并 reload 相应实例。目录挂载能看到宿主目录里的原子替换。单文件 bind 锁定旧 inode，用新容器加载原子替换后的文件。相同来源在链中出现两次时，执行 `policy external_example-0 config save` 可把该实例的参数保存到来源目录；另一个实例继续使用自己的内存版本。开发覆盖、配置保存与 reload 是独立操作。

## 版本化配置迁移

为需要迁移的策略在 `bundle.json` 中声明整数 `config_schema_version` 和 `migration_entry`，如 `policy_migrations:migrate_config`。模块由策略镜像内的解释器加载。SDK 的 `MigrationInput` 提供 `from_version`、`to_version`、配置文档、模板和原文件哈希。回调返回 `MigrationResult`，其中包含目标版本、修改后的文档和要移除的相对路径。私有 `config-state.json` 保存来源 ID、已应用版本和已退役路径。

对已有配置的首次迁移从版本 0 开始。回调应校验旧文档的结构，拒绝歧义。setup 用短生命周期、只读、无网络的策略镜像运行迁移，向它传入 JSON。选定来源的普通 setup 会先准备迁移所需镜像，`--config-only` 使用已准备好的镜像。仅从模板建立的全新配置直接记为当前版本。发现和帮助只读取元数据。

可管理的输入包括 `policy.yaml`、现有 `model.json`、`provider.yaml`、`providers/*.yaml` 和配置模板指定的文档。宿主工具复核来源、文件哈希与相对路径，保留 YAML 注释，备份已有内容后写入。旧目录中的夹爪字段也可用原离线命令显式迁移。升级事务默认只对外部来源预检；需要在该事务中提交配置变化时，使用候选清单及 `--migrate-source SOURCE`。迁移镜像、所需 SDK、能力或依赖资源缺失时预检会给出来源名。详见 [升级与回滚](upgrade.md)。

## 可安装的公开类

所有 `main.py` 导出的 `Policy` 与下表中的公开类是同一个对象。全部 18 个来源包版本均为 `0.2.0`，声明 `bundle_version: 2`、`policy_api_version: 2`、`sdk_requirement: ">=0.20.0,<0.21"`，配置仍为 schema 3。在线部署与离线调用的公共契约见 [策略作者规范](policy-authoring.md) 与 [离线执行与 Notebook](policy-offline.md)。

| 分组 | 来源（`source_id`） | Python 导入 | 配置模板与说明 |
| --- | --- | --- | --- |
| 基础 / 范例 | `hold` | `rc_hold_policy.HoldPolicy` | [README](../policy/hold/README.md) · [policy.yaml.example](../policy/hold/policy.yaml.example) |
| 基础 / 范例 | `example` | `rc_example_policy.ExamplePolicy` | [README](../policy/example/README.md) · [policy.yaml.example](../policy/example/policy.yaml.example) |
| 本地模型 / 历史 | `qwen35_single` | `rc_qwen35_policy.Qwen35Policy` | [README](../policy/qwen35_single/README.md) · [policy.yaml.example](../policy/qwen35_single/policy.yaml.example) |
| 本地模型 / 历史 | `qwen35_twostage` | `rc_qwen35_twostage.Qwen35TwoStagePolicy` | [README](../policy/qwen35_twostage/README.md) · [policy.yaml.example](../policy/qwen35_twostage/policy.yaml.example) |
| 本地模型 / 历史 | `qwen35_history` | `rc_qwen35_history.Qwen35HistoryPolicy` | [README](../policy/qwen35_history/README.md) · [policy.yaml.example](../policy/qwen35_history/policy.yaml.example) |
| 本地模型 / 历史 | `qwen35_history_lift2` | `rc_qwen35_history_lift2.Qwen35HistoryLift2Policy` | [README](../policy/qwen35_history_lift2/README.md) · [policy.yaml.example](../policy/qwen35_history_lift2/policy.yaml.example) |
| 本地模型 / 历史 | `a2_optimized` | `rc_a2_optimized.A2OptimizedPolicy` | [README](../policy/a2_optimized/README.md) · [policy.yaml.example](../policy/a2_optimized/policy.yaml.example) |
| 本地模型 / 历史 | `a2_optimized_lift2` | `rc_a2_optimized_lift2.A2OptimizedLift2Policy` | [README](../policy/a2_optimized_lift2/README.md) · [policy.yaml.example](../policy/a2_optimized_lift2/policy.yaml.example) |
| 本地模型 / 历史 | `pi05` | `rc_pi05_policy.Pi05Policy` | [README](../policy/pi05/README.md) · [policy.yaml.example](../policy/pi05/policy.yaml.example) |
| 本地模型 / 历史 | `pi05_lift2` | `rc_pi05_lift2.Pi05Lift2Policy` | [README](../policy/pi05_lift2/README.md) · [policy.yaml.example](../policy/pi05_lift2/policy.yaml.example) |
| MaaS | `a2_maas` | `rc_a2_maas.RemotePolicy` | [README](../policy/a2_maas/README.md) · [policy.yaml.example](../policy/a2_maas/policy.yaml.example) |
| MaaS | `sage_maas` | `rc_sage_maas.SagePolicy` | [README](../policy/sage_maas/README.md) · [policy.yaml.example](../policy/sage_maas/policy.yaml.example) |
| MaaS | `sage_maas_lift2` | `rc_sage_maas_lift2.SagePolicy` | [README](../policy/sage_maas_lift2/README.md) · [policy.yaml.example](../policy/sage_maas_lift2/policy.yaml.example) |
| MaaS | `internvla_maas` | `rc_internvla_maas.InternVLAPolicy` | [README](../policy/internvla_maas/README.md) · [policy.yaml.example](../policy/internvla_maas/policy.yaml.example) |
| MaaS | `openwam_maas_acone` | `rc_openwam_maas_acone.OpenWAMPolicy` | [README](../policy/openwam_maas_acone/README.md) · [policy.yaml.example](../policy/openwam_maas_acone/policy.yaml.example) |
| MaaS | `openwam_maas_lift2` | `rc_openwam_maas_lift2.OpenWAMPolicy` | [README](../policy/openwam_maas_lift2/README.md) · [policy.yaml.example](../policy/openwam_maas_lift2/policy.yaml.example) |
| LLM | `llm_direction` | `rc_llm_direction.DirectionPolicy` | [README](../policy/llm_direction/README.md) · [policy.yaml.example](../policy/llm_direction/policy.yaml.example) |
| LLM | `llm_failure` | `rc_llm_failure.FailurePolicy` | [README](../policy/llm_failure/README.md) · [policy.yaml.example](../policy/llm_failure/policy.yaml.example) |
