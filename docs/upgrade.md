# 升级、回滚与中断恢复

命令由内部候选的 scripts/release/upgrade.py 提供。--root 指向现有部署，而 --candidate 指向经过核对的候选 manifest.json。保留旧镜像和 releases/<release_id>/，以便恢复原组合。执行期间暂停手工编辑配置。

1. 使用 `--plan --candidate <manifest>` 验证制品哈希并预览镜像、开发覆盖、配置路径、前后哈希和变更行区间。预演不会写入活动文件或停止服务。
2. 使用 `--apply --candidate <manifest>` 导入缺少的镜像，验证 socket 访问，冻结配置写入，再调用部署原有的退出证明流程。旧组完成清理后，按 journal 写入列出的文件。最后原子替换 state/release-state.json。
3. 目标以暂停方式启动并验证健康。验证期间 RC 的控制循环禁止发送动作。校验完成后解除事务屏障，策略保持暂停。
4. 使用 `--rollback` 回到当前事务的上一个已登记版本。工具先清理新组，再恢复旧配置与镜像。首次安装没有旧发行身份，回滚后部署停止。
5. 遇到中断，处理输出中的磁盘、镜像、权限、reader 或配置哈希问题，然后用 `--recover` 续作，或用 `--rollback` 选择回退。强制退出会返回非零并保留可继续核查的事务状态。

使用可重复的 `--migrate-source 来源` 可把选定策略的配置迁移纳入事务。预演迁移时本机需已有对应的候选镜像。候选镜像启用的外部来源默认只执行兼容预检。

需要显式替换配置时，使用可重复的 `--config SOURCE:相对路径=候选文件`。RC 自身配置使用 `@rc:rc.mock.yaml`。预检和提交都检查源目录与文件身份。同一物理目的不能指定两次。每个文件单独原子替换，跨来源提交的可恢复性由私有 journal 和 before/candidate 副本提供。开发覆盖路径记录在事务中，回滚镜像后仍使用原有开发文件。

详情保存在 state/upgrades/<事务>/journal.json。pending.json 指向未完成的事务。恢复时保留这些文件，以及 outputs/runtime 和 outputs/recovery 下的设备/进程证明。

升级至 `0.20.0` 时须同步更新 RC、`rc-policy-sdk`、各来源包与 bundle v2（配置迁移工具仅处理配置数据，不提供旧四函数代码兼容层），详见 [0.20.0 迁移说明](releases/0.20.0.md) 与 [候选兼容性](compatibility.md)。
