# 版本变更

## 未发布

移除内置策略 `qwen35_history`（ACOne）与 `qwen35_history_lift2`（LIFT2）。对应机型可分别使用 [a2_optimized](policy/a2_optimized/README.md) 和 [a2_optimized_lift2](policy/a2_optimized_lift2/README.md)。已有部署请在正常停机后将旧来源的本地文件移出 `policy/` 保存，检查启动策略、链成员、开发覆盖和脚本中的来源名，再按新来源的模板核对 checkpoint、设备统计量和夹爪配置。

## 0.20.0 Policy API v2

全部可执行来源改为可安装类，同一类可由在线 Worker 或离线 session 调用。新增显式结果、只读调用数据与本地服务；core/host 依赖分离，bundle 升为 v2，旧函数入口不再加载。详见 [迁移说明](docs/releases/0.20.0.md)。

## 0.19.0 内部候选

- 可执行策略按来源独立交付，支持按来源选择镜像或开发覆盖。外部目录和同源重复实例使用明确的来源映射。
- 新增独立 bundle 合同、结构化策略事件、录制会话版本，以及带阶段确认的部署生命周期。
- 核心候选使用带校验和的 wheels、镜像和配置模板。配置切换、失败恢复与回滚使用持久事务记录。

详见 [候选说明](docs/releases/0.19.0.md)。
