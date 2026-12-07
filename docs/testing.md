# 测试与验收

默认按改动选择定向用例。完整接口回归、整套 Docker smoke 和完整策略矩阵仅在本轮明确授权后运行。配置模板、测试程序和合成测试夹具随源码维护。每次运行的报告、日志、截图、JUnit 和性能采样放在本机 `dist/verification/<run>/`。

## 按改动选择测试

| 改动范围 | 定向检查 | 获得全量验收授权时的入口 |
|---|---|---|
| RC 内部实现 | 对应 RC 单测，加 example 或 example 自链 | `python3 scripts/test_scope.py` |
| 单个策略的实现、配置、镜像或依赖 | 该来源目录的用例和相关根目录用例 | `python3 scripts/test_scope.py --policy <来源名>` |
| RC 与 SDK 或策略的公共契约 | 为 example 补充相应行为的用例并运行 | `python3 scripts/test_scope.py --interface` |

涉及多个来源的共享实现时，分别覆盖全部受影响来源。Docker、真实模型、ROS 和硬件各自需要对应的环境，跳过项单独记录。容器生命周期与 IPC 的检查入口见 [example](../policy/example/README.md)，隔离的 ROS 仿真见 [connector](connectors.md)。

## 候选发布的验证

`scripts/release/render_verification.py` 将命令、日志、JUnit 和结果绑定到候选清单、Git 提交、运行环境与镜像摘要。为每个候选选择新的本地证据目录，传给 `--directory`。以下命令用已有制品复跑一项定向检查。

```sh
export RC_TEST_CANDIDATE=/path/to/candidate/manifest.json
evidence=dist/verification/my-candidate
mkdir -p "$evidence"
python3 scripts/release/render_verification.py --manifest "$RC_TEST_CANDIDATE" --directory "$evidence" run \
  --gate core-images --junit "$evidence/core.xml" -- python3 -m pytest --noconftest -q \
  -c policy-contract-tests/pytest.ini policy-contract-tests/test_candidate_images.py --junitxml="$evidence/core.xml"
python3 scripts/release/render_verification.py --manifest "$RC_TEST_CANDIDATE" --directory "$evidence" render
```

使用 `render --require-core` 检查核心门禁；缺失、失败或跳过的核心检查会返回非零。升级演练还需要 `RC_TEST_PREVIOUS_CANDIDATE` 指向上一份候选清单。执行方法见 [发布指南](release.md) 和 [升级流程](upgrade.md)。

## Policy v2 的两类合同

`scripts/release/check_policy.py` 提供三级检查：`--level static` 仅校验 bundle 与 AST，不导入业务代码；`--level direct` 使用普通 NumPy 图像和显式替身，在仓库外的隔离解释器（`python -I`）验证公开类；`--level ipc` 单独加入真实 POSIX 借用、释放确认和泄漏检查，需安装 `rc-policy-sdk[host]`。核心导入隔离、初始化失败、配置事务、旧绑定失效及链结果聚合有独立定向用例。来源各自保留 `tests/contract_case.py` 与直接调用测试；测试替身不等于真实模型验收。

安装契约检查包括 core 仅依赖 NumPy、`host` extra 引入 `posix-ipc`、`main.py` 与来源包导出同一个公开类，以及 Policy API v2 / bundle v2 / SDK `0.20.0` 版本边界。完整命令见 [离线执行与 Notebook](policy-offline.md#定向合同检查)，公共契约见 [策略作者规范](policy-authoring.md#链与验收边界)。
