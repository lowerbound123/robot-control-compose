# 轻量 connector

源码部署可按需选择 [MuJoCo 或 Isaac Sim 的 ACOne connector](simulation.md)。两个来源在独立环境里运行，支持受管启动、同机外部会话及三路相机。

RC 通过独立 connector 容器读取设备状态、请求图像和发送目标。`acone` 封装原有 ROS 2 接口，`mock` 提供同一接口的模拟设备。RC 与 mock 镜像不包含 ROS；ACOne 使用 Humble / Python 3.10。厂商驱动仍由现场独立启动。

单独构建 ACOne 可运行 `docker compose -f connector/acone/compose.yaml build connector`。构建只读取 connector 自己的依赖锁、入口脚本以及 `ros_ws/src` 下的 `arx5_arm_msg` 和 `robot_control_test_msgs` 两个消息包。RC 的解释器和依赖由 RC 镜像单独构建。

ACOne 在同一容器内运行两个 ROS 2 节点。主进程订阅双臂状态和相机，解码图像并处理查询。命令子进程独占动作 socket，按 FIFO 发布 `RobotCmd`，支持逐臂 `qpos`、`epos` 和夹爪。连接就绪需要两臂反馈新鲜，且两个命令 publisher 均匹配到订阅者。每次发布前会检查本次请求涉及的所有臂，任一臂缺少订阅者时整条请求失败。回执列出实际发布的臂，并携带主进程采到的反馈序号，两臂反馈不齐、无效或过期时序号为空。命令子进程意外退出会结束本次连接，已提交的动作不会重发。

`lift2` 使用独立 ROS 1 Noetic Python 通信包 / CPython 3.10 镜像，支持双臂关节控制、末端状态查询与三路 RGB。包含 `epos` 的请求整条失败；配置、消息单位与定向验收见 [LIFT2 connector](lift2.md)。

ACOne 和 LIFT2 的控制频率统一为 RC 的 `frequency_hz: 30`。connector 本身不管理控制周期，切换设备也不改变 RC 频率；已有配置修改后需重启 RC 生效。

## 配置和启动

RC schema 3 的连接配置为：

```yaml
schema_version: 3
connector_directory: ../connector
connectors:
  body:
    source: mock
    config: devices/default.yaml
robot:
  connector: body
```

`body` 是实例身份，`mock` 是来源目录。第一版只允许一个实例；内部连接、缓存、容器和清理记录按实例寻址，来源相同不代表实例相同。相对 `connector_directory` 从 RC 配置目录解析，设备配置路径从来源目录解析；也可显式引用 RC 容器中可读的绝对配置路径。

```bash
# 首次部署 example 和无 ROS 的 mock connector
./setup.sh --policies example --connectors mock
./scripts/compose.sh build ipc-anchor robot-control
./scripts/compose.sh up -d --no-build

# 使用 ACOne 时显式构建其镜像，修改设备配置后启动。
./setup.sh --policies example --connectors acone
./scripts/compose.sh -f compose.acone.yaml up -d --no-build
```

setup 只初始化缺失的 `connector/*/devices/*.yaml`，不覆盖已有设备配置。ACOne 的 topic、消息类型、namespace、反馈超时和 `ros_domain_id` 位于 `connector/acone/devices/robot-main.yaml`。ROS 模拟器使用同目录的 `ros-test.yaml`。这些参数属于连接配置；修改后通过命名 profile 执行 `connector switch <名称>` 重新创建 connector，或重启整个部署。切换成功后 policy 保持暂停。

旧部署通过 RC 环境变量设置的 ROS 域，需要写入设备配置的 `ros_domain_id`。ROS 模拟器的 `ROS_DOMAIN_ID` 仍需与 `ros-test.yaml` 一致，默认均为 83。RMW 和 ROS 网络设置由 `connector/acone/compose.yaml` 管理，不再通过 RC 容器环境传递。

旧 `robot.backend` 配置会明确报迁移错误。迁移时将旧 `robot` 中除 `backend` 外的设备字段移入对应来源的设备 YAML，再用上面的 `connectors` 与 `robot.connector` 引用替换。也可用 `robot: {profile: acone}` 选择命名连接，具体结构与手动重试规则见 [connector 热切换](connector-switching.md)。设备 YAML 保存限速和复位基准。RC YAML 保存默认限速、控制频率和策略配置。不要把私有 YAML 或运行产物提交到版本库。

### 设备复位基准

在当前 connector 引用的设备 YAML 中设置可选的 `reset_qpos`。它包含 14 个绝对目标，顺序为左臂 6 个关节、左夹爪、右臂 6 个关节、右夹爪。关节用弧度，夹爪用各设备的原生单位。省略整个字段时，14 个目标均为零。

```yaml
# connector/lift2/devices/robot-main.yaml
reset_qpos: [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0]
```

普通 `reset` 和 `policy switch <策略> --reset` 都使用当前连接的基准，并遵循生效的限速。编辑后重新连接设备即可生效。MCP `props.reset_qpos` 和录制配置的顶层 `reset_qpos` 给出已连接设备的有效基准。

从旧版本升级时，若要沿用 RC 主配置中的非零 `reset_qpos`，请把该值移入对应设备 YAML。设备文件缺省时按全零复位，即使旧 RC 主配置中仍有非零值。

### 限速配置归属

限速仍由 RC 控制线程执行，connector 不增加插值或控制循环。有效配置按“内置默认 → RC `safety` → 当前设备 `safety`”覆盖；`epos` 按叶字段覆盖，14 维 `max_delta_per_step` 整体覆盖。`enabled` 同样遵循覆盖顺序。RC 提供回退值，不与设备配置叠加成第二层限速。

RC 内置值和新配置模板保持 `enabled: true`、`reference_frequency_hz: 50`，14 维 `max_delta_per_step` 与三个 `epos` 速率都为有限值 `1000000.0`，使常规目标默认不触发限速。mock、ACOne 和 ros-test 的设备模板保存原有设备限速。未提供设备 `safety` 的 connector 使用 RC 回退值；省略 RC `safety` 时使用内置值。`frequency_hz` 仍归 RC，qpos 单步限值仍按 `max_delta_per_step × reference_frequency_hz / frequency_hz` 换算。

首次连接、显式切换（包括同名切换）和故障重试会读取并冻结设备参数。非法限速在预检查阶段报错，切换预检查失败不会影响旧连接。旧命令排空、新连接就绪后，由控制线程同步安装新限速器，以新设备反馈为起点。运行期间编辑文件不会改变已生效参数；下次重新连接生效，普通 policy 重载不重新读取设备文件。

`config rc show` 显示 RC 回退配置；MCP `props.safety` 和录制元数据顶层 `safety` 显示当前绑定的有效配置。setup 校验设备限速但不覆盖已有私有设备文件；已有 RC 自定义限速继续作为回退。升级现有部署时，可将设备专用的旧 `safety` 放入对应设备文件，再按需要将 RC 回退调整为大值；不会自动改写私有参数。

基础 Compose 仍只有 RC 和 ipc-anchor。RC 的生命周期线程动态创建 connector，加入 anchor 的 IPC，并使用独立的 connector RPC 卷；policy 不挂载这个调用端点。ACOne 和 LIFT2 connector 使用 ROS 所需的 host network，RC 保持基础网络配置。

ACOne 部署的 MCP 也通过基础 Compose 的本地端口映射访问。若旧部署为 WebUI 配置过 `RC_WEBUI_UPSTREAM=host.docker.internal:4000`，迁移时移除这个旧覆盖，使用默认的 `robot-control:4000`。

## 接口与动作语义

- `get_state(since)`：查询最新缓存及有界反馈历史；保留源采样序号、时间与错误。
- `get_images(cameras)`：将当前缓存发布到共享内存，返回描述符、元数据和租约 ID。
- `send_targets(targets)`：逐臂发送 `qpos` 或 `epos` 绝对目标，返回每臂发布结果。
- `release_images(ids)`：明确释放读取完成的图像租约；重复释放不重复减引用。
- `close()`：停止新请求，在同一个退出期限内排空已提交动作并关闭设备。

动作与查询使用不同 Unix socket。请求 ID 关联回执，不参与控制权判断。connector 按 FIFO 调用设备接口，无控制循环、动作有效期、授权心跳、插值或自动重发。`take/pause/switch` 只影响 RC 后续产生的目标；已提交的 A1、A2 仍排在新目标 B1 前执行。

RC 区分提交与确认位置，允许在等待回执时继续按配置 Hz 提交。只有完整目标的全部发送步骤确认成功，才增加 `consumed_actions`。已经提交或开始插值的前缀不会被新的异步推理结果覆盖。部分发布与结果不确定会使 RC 停止新增动作；已经提交的命令不会自动撤销或回滚。队列有界，满时明确报错，不丢弃旧命令腾位。

发布成功只表示设备发送函数成功返回，不表示机械臂到位。人工运动仍依据最终发布边界之后的新鲜反馈判断到位。RC 内部控制权和 policy 请求代次继续生效，但不会发送给 connector 用于取消旧动作。

可选的 `target_rejection_v1` 能力只覆盖有明确证据的发布前拒绝。所有目标臂必须为 `not_published`，无发布事件，且回执带有可识别的拒绝原因及目标臂。RC 按提交时的连接、控制权、动作缓存代次和操作归属处理回执。旧操作的明确拒绝只作记录，不会使后来的复位、手动运动或策略任务失败。部分发布、结果不确定、断连和旧驱动的发布失败仍走原故障路径。

当前目标被明确拒绝时，RC 暂停策略，保留控制权、仍在运行的模型、录制及连接，不消费被拒的目标。等待在途回执收齐和更新的双臂反馈后再建立保持位置。若 `policy switch <id> --reset` 的复位被拒绝，切换报告失败，不会继续初始化新组。此时旧组已在复位前退出。

## 图像和读者

```text
相机 → connector 内存缓存
RC get_images → POSIX 共享内存完整快照 → 小描述符
RC 只读映射并复制 → 关闭映射 → release_images
RC 自有缓存 → 预览／录制／现有 policy 图像池
```

像素不经过 socket，不编码成 Base64，也不生成传输用临时图片文件。没有 `get_images` 请求时不会发布新的共享内存快照。写完后才返回描述符；租约存在时不覆盖该槽。槽不足明确报错。

RC 采集线程合并消费需求，录制线程读取本地不可变缓存。反馈年龄按设备报告的年龄加上本次 `get_state` 的整个往返耗时及后续缓存时间保守估计，超过 `feedback_timeout_s` 时按反馈过期处理。

TUI 预览只为更新过的帧申请共享内存，显示进程复制像素后显式释放租约。空闲后首次请求会等待后台取得新快照。若某路缺帧或明确报错，RC 可保留原图供预览标记最后画面，但不会将它作为有效输入交给策略。刷新成功后重新使用该路图像。

向 policy 发布观测时，三路相机都必须成功写入本轮图像池。某路没有空闲槽位时，RC 发出警告，跳过本次观测和推理，不分配新的观测 ID，也不将其他路的新帧与旧槽拼接。读者释放后可在后续周期重新采样。连续等待达到当前设备的 `camera_timeout_s`（默认 2 秒）会触发 RC 控制故障，不能借此强制回收未确认的租约。

采样序号和时间属于来源帧，不随查询或复制更新。RC 输入租约和 policy 输出租约相互独立；读者必须明确释放，断连不是释放证明。异常退出时保留未确认资源与恢复记录，只有相应读者退出证明成立后才能回收。

## 验证

```bash
python3 scripts/test_scope.py
python3 scripts/test_scope.py --interface
python3 tests/example_docker_smoke.py --evidence-dir /tmp/connector-example
python3 tests/example_docker_smoke.py --ros --evidence-dir /tmp/connector-ros
python3 tests/manual/connector_acceptance.py --duration 30 --record --output /tmp/connector-cadence.json
```

Docker 验收使用隔离部署，`--ros` 使用独立 ROS 模拟器及随机 namespace/domain，并明确检查 RC 镜像无法导入 rclpy。可以用 `RC_TEST_RC_IMAGE`、`RC_TEST_ANCHOR_IMAGE` 指定测试镜像。实测报告区分配置频率、实际提交频率和回执延迟。Mock、Docker 和 ROS 模拟器不能替代真机验收。
