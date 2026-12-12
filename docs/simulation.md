# ACOne 仿真接入

`mujoco` 和 `isaacsim` 是两个可选的源码 connector。两者都复用 RC 的设备接口、控制线程、图像租约、录制和策略容器。Ubuntu 是 RC 的目标部署平台。macOS 也能单独运行 MuJoCo、三路相机、图形窗口和 SDK 验收。GPU、接触模型和标定仍需在部署机验证。正式发行包未包含这两个来源。

## 准备一个来源

在 Linux 源码部署的项目根目录执行。以下示例选用 MuJoCo。宿主需有 Python 3 和支持 7z 的 `bsdtar`（Ubuntu 的 `libarchive-tools`）。默认安装不会下载模型或仿真引擎。

```bash
./setup.sh --policies example --connectors mock,mujoco
python3 scripts/prepare_simulation.py --engine mujoco
./scripts/compose.sh build ipc-anchor robot-control
./scripts/compose.sh up -d --no-build
./scripts/attach.sh
```

可同时选择 `--connectors mock,mujoco,isaacsim`，后续单独重建用 `./scripts/build.sh connector:mujoco` 或 `./scripts/build.sh connector:isaacsim`。MuJoCo 3.3.7 镜像默认用 OSMesa 离屏渲染。实际吞吐量取决于 CPU 和场景。

Isaac Sim 选用 [NVIDIA 5.1.0 容器](https://docs.isaacsim.omniverse.nvidia.com/5.1.0/installation/install_container.html)。先核对该版本的 [GPU、系统与驱动要求](https://docs.isaacsim.omniverse.nvidia.com/5.1.0/installation/requirements.html)、镜像拉取权限和 NVIDIA Container Toolkit。仅在已接受 NVIDIA 许可后为转换和受管验收显式设置 `ACCEPT_EULA=Y`，并在本机 `connector/isaacsim/devices/acone.yaml` 设 `simulation.accept_eula` 为 `true`。模板默认为关闭。受管模式还需要支持 `gpus: all` 的 Compose。

```bash
./setup.sh --policies example --connectors mock,isaacsim
python3 scripts/prepare_simulation.py --engine isaacsim
```

## 原生 MuJoCo

在源码根目录执行。以下入口只运行仿真或验收进程，不启动 RC、策略、ROS 或硬件。完整在线控制仍按上面的 Ubuntu Docker 流程部署。仅需原生测试时可以跳过 Docker 构建。

| 环境 | 准备条件 | 离屏渲染 | 窗口模式 |
|---|---|---|---|
| Ubuntu 22.04 / 24.04 | 下列系统包，Python 3.10–3.12 或 uv | 默认 OSMesa，可显式设置 `MUJOCO_GL=egl` | GLFW，需图形会话 |
| macOS Apple Silicon | 原生 arm64 Python 3.10–3.12 或 uv、Xcode 命令行工具、系统 bsdtar | CGL，需有权连接 CoreGraphics | 启动器自动使用 [mjpython](https://mujoco.readthedocs.io/en/3.3.7/python.html#passive-viewer) |

Ubuntu 原生运行需要以下系统包。只用容器时，宿主保留上文的模型解包工具即可。

```bash
sudo apt-get update
sudo apt-get install -y python3-venv python3-dev build-essential libarchive-tools libosmesa6 libgl1 libegl1 libglfw3
```

首次安装读取 `connector/mujoco/requirements.lock`。有 uv 时用它创建 Python 3.11 环境，否则通过当前 Python 的 venv 和 pip 安装。依赖保存在 `.cache/mujoco/<平台>-<架构>/`。更新锁文件后重新执行 setup。测试使用程序生成的几何体与真实 MuJoCo，无需 ACOne 归档，安装后可断网运行。

```bash
python3 scripts/mujoco_native.py setup
python3 scripts/mujoco_native.py test
```

确认模型使用条件后，再准备 ACOne。显式执行 prepare 才会在缺少缓存时下载模型，离线可加 `--archive /path/to/acone.7z`。原生与容器共用下文的场景目录和 ACTIVE 指针。已有业务场景时请先确认切换安排。

```bash
python3 scripts/mujoco_native.py prepare
python3 scripts/mujoco_native.py verify
python3 scripts/mujoco_native.py serve --gui
```

`verify` 默认只启动临时受管仿真进程并在完成后退出。`serve --gui` 在前台打开三维窗口，关闭窗口或按 Ctrl+C 退出。去掉 `--gui` 即为离屏模式，可加 `--physics-hz 240 --camera-hz 30` 调整频率。macOS 出现 `invalid CoreGraphics connection` 时，请在有桌面权限的本机终端运行。

需要验证外部模式时，在第一个终端启动 `python3 scripts/mujoco_native.py serve --gui --verification`，然后在第二个终端运行 `python3 scripts/mujoco_native.py verify --mode external`。验收会移动仿真机械臂，连接端点仅为 `verify.sock`。外部世界在断开后继续运行，重连必须等到新物理反馈和三路新图。结束后关闭第一个终端中的仿真进程。

### Ubuntu 软件渲染调优

如果部署机用 OSMesa 且画面吞吐不足，准备场景时可加 `--fast-render`。用下面任一入口执行。此选项关闭光源投影和离屏多重采样，保留相机分辨率、视点、碰撞和物理参数。光照和边缘像素会变化，评估视觉策略时应固定相同的档位与场景摘要。

```bash
# Ubuntu 容器转换
python3 scripts/prepare_simulation.py --engine mujoco --fast-render

# 原生转换
python3 scripts/mujoco_native.py prepare --fast-render
```

这会生成独立的场景摘要并更新 ACTIVE。去掉 `--fast-render` 并用同一份原始标定重新准备即可恢复默认画质。两种方式都需重启使用旧场景的仿真进程。验收报告中的 `render_profile` 和 `resolution` 可用于核对。

### 原生进程的连接范围

同机通信依赖 Unix socket 和只读 POSIX 共享内存文件描述符。macOS 原生进程与 Docker Desktop 或 OrbStack 中的 Linux 进程不能直接共用这条通道。Mac 上可分别验证本机原生进程和完全位于 Linux 容器内的流程。

## 模型、场景和标定

准备工具只在显式调用时取用 [ARX 的无手柄 ACOne](https://github.com/ARXroboticsX/ARX_Model/tree/a45e8dbb4b1844ae7aef62d16182e5f1724da6d3/AC%20one/URDF)，原归档 SHA-256 为 `645ad9df9f194d9785fb3ae7a2a31f3b7183fd801ea311b6d80b917bf4bf7b3f`。请核对模型使用条件。仓库不分发模型。工具保留原包，只提取清单中的 URDF 和 STL 到工作副本。

- 默认缓存位于 `cache/simulation/`。离线用 `--archive /path/to/acone.7z`，校验规则不变。使用 `--force` 重新转换。转换默认在目标 connector 镜像内运行。具备对应引擎及依赖的解释器可用 `--native`。
- 复制 [标定模板](../packages/simulation-common/src/rc_sim/acone.json) 到本地忽略目录，按需修改并传入 `--calibration <文件>`。启动时不联网。转换成功后更新 `connector/<来源>/.cache/ACTIVE`，指向同目录下以清单摘要命名的场景包。这样 RC 可以通过原有只读来源挂载预检查场景，外部应用也能读取同一包。转换失败保留上一份有效场景。更新后重新启动外部桥接进程，再重新连接。
- 无手柄版的左臂依次为 `left_joint1…6`，右臂为 `right_joint11…16`。两只手分别驱动第 7、8 和第 17、18 号移动关节。夹指的开合方向由各自轴和 `closed_m`、`open_m` 两元素配置决定，缺省使用模型上下限。模板把 ACOne 的 −3.4 和 0 作为开、合示例。反馈投影为一个开度，`finger_skew` 标出两指归一化位移差。
- 末端 XYZ 使用米，角度遵循 RC 的 `xyz` 欧拉角弧度约定。每臂 `tcp`、`tool_rpy`、`base_offset` 和 `base_rpy` 定义工具点及基座变换。未指定的旋转和基座偏移为零。模板使用模型基座，需要与实际策略坐标和工具偏置核对。
- `effort` 来自 MuJoCo 执行器广义力或 Isaac Sim 关节测量值，夹爪分量按开度坐标换算。不能视为真机电机电流。三路相机为 `head`、`left_wrist`、`right_wrist`。模板中的局部视点、视线、上方向、视场角、驱动增益、桌面、夹爪行程和接触参数均需实测。两引擎的相同初始配置不保证轨迹完全一致。

## 连接与切换

| RC 命令 | 连接方式 | 切走后的行为 |
|---|---|---|
| `connector switch mujoco-acone` | 受管 MuJoCo | 关闭旧世界，切回时载入初始场景 |
| `connector switch isaacsim-acone` | 受管 Isaac Sim | 关闭旧应用，切回需要重新预热 |
| `connector switch mujoco-acone-external` | 同机外部 MuJoCo | 外部进程与场景继续存在 |
| `connector switch isaacsim-acone-external` | 同机外部 Isaac Sim | 外部应用与场景继续存在 |

使用 `connector list` 和 `connector status` 检查。热切换成功后保持暂停，明确 `resume` 才恢复策略。普通 `reset` 仍按限速回到设备配置中的 `reset_qpos`，不会重建世界。更换标定或初始姿态时同时核对本机复位配置。暂停策略期间物理世界可以继续运动。

### 受管模式

SDK 主进程和仿真子进程使用同一个动态 connector 容器。物理频率和渲染采样上限在设备 YAML 中设置，缺帧不会更新原帧时间。RC 的 `frequency_hz` 独立生效。Isaac Sim 通过镜像配套的 `python.sh` 启动子进程，由独立的 Python 环境运行 SDK 服务。冷启动和显存需求须单独实测。

MuJoCo 每步积分后更新相机变换和执行器力，再采样同一步的状态和图像。渲染耗时较长时，仿真线程可连续执行物理步以追上墙钟，追赶的时间上限取 16 个物理周期、2 个相机周期、80 毫秒三者的最小值。错过的画面不补渲染，动作仍按 FIFO 逐条处理。若 Ubuntu 的 CPU 离屏渲染明显拖慢物理推进，可降低 `camera_hz` 或场景分辨率，再对比实测结果。

### 同机外部模式

外部应用与 RC 部署共用同一个 Linux 主机、源码工作目录和用户权限。不要让两个发布者同时占用同一实例。先在装有对应引擎、NumPy 和 `posix-ipc==1.3.2` 的环境启动桥接程序。下列两条启动命令按需选择一条。使用独立临时依赖目录或虚拟环境，保留官方安装目录原样。

```bash
export PYTHONPATH="$PWD/packages/simulation-common/src:$PWD/packages/connector-sdk/src:${PYTHONPATH:-}"
python3 connector/mujoco/runner.py serve --gui
"$ISAAC_SIM_ROOT/python.sh" connector/isaacsim/runner.py serve --gui
```

去掉 `--gui` 可无界面运行。外部进程使用自己的 `--physics-hz`、`--camera-hz` 参数。端点是来源目录的 `.cache/bridge.sock`。只有一个活动发布会话，模型摘要必须一致。若上次异常退出留下端点，先确认旧实例、在途动作和读者均已清理，再处理残留。断连本身不能证明读者已退出。

已有应用也可加载对应来源的 `adapter.py`。分别通过 `Engine.from_live(model, data, renderer)` 或 `Engine.from_live(world, arm, cameras, cube)` 包装已初始化的同一场景，调用 `rc_sim.entry.attach_external(source_dir, engine)`。在主线程每个物理步前调用 `bridge.before_step()`，根据返回值按需渲染，宿主推进一次后调用 `bridge.after_step()`。退出时调用 `bridge.close()`，由宿主释放自身对象。不要再调用 `bridge.run()`。宿主暂停物理或停止供帧超过时限会触发 RC 故障路径。

### 动作和图像

SDK 的 `send_targets` 仍按 FIFO 逐条提交。执行器写入前先完成所有目标臂的校验和逆解。当前目标被明确拒绝时会保留连接并暂停策略。已经提交的其他动作可以继续完成。排空后 RC 等待两臂新反馈，重建保持起点，再由用户修正目标并显式恢复。未知发布结果、部分发布、失联、反馈过期仍按连接故障处理。

用 `connector status` 中的 `last_rejection` 和 `rejection_draining` 查看原因及收尾状态。`last_rejection` 记录提交时的连接代次 `generation`、控制权代次 `control_epoch`、动作缓存代次 `buffer_generation`、来源 `source` 和操作 ID `operation_id`（没有对应操作时为 `null`）。`stale=true` 表示迟到的拒绝属于旧操作，不会打断新操作。排空期间保留触发本轮暂停的首个拒绝原因。

仿真端仅在取图请求时创建一次性 POSIX 共享内存快照，通过本机 Unix socket 传递只读句柄。connector 复制后释放上游租约，RC 复制 SDK 输入池后释放下游租约。通信中断时未确认的上游租约会隔离并占用容量，不能用新帧覆盖。跨机器网络传输未启用。

## 单独验收一组真实引擎

准备对应引擎场景、镜像及部署机后运行。脚本仅访问指定仿真来源，使用独立的 SDK 进程。外部模式先单独执行上文的 `serve` 命令并加 `--verification`，创建独立测试世界与 `.cache/verify.sock`，不要在业务场景运行。验收会移动仿真机械臂和夹爪。

```bash
python3 scripts/verify_simulation.py --engine mujoco --mode managed
python3 scripts/verify_simulation.py --engine mujoco --mode external
python3 scripts/verify_simulation.py --engine isaacsim --mode managed
python3 scripts/verify_simulation.py --engine isaacsim --mode external
```

每次选择一组，检查模型摘要、三路 RGB、关节与末端、混合动作、无解拒绝、测试方块落在桌面、租约及重接后的世界标识。按 `direct_config.DEFAULTS` 检查最终发布后的连续反馈。报告在 `dist/verification/simulation-<时间>-<标识>/`，含请求、日志和能完成写出的结果。容器启动前失败或未得到完整结果不能算通过。此脚本不认证实际抓取、视觉策略成功率、全量接口或真机行为。

容器验收仍是默认路径。已有独立 MuJoCo Python 环境时，可给 `scripts/verify_simulation.py --engine mujoco` 增加 `--native`。报告中的 `submit_hz` 是请求提交频率，`hold_applied_hz` 按连续保持动作的仿真应用回执计时。`receipt_p95_ms` 统计全部请求，包括 12 条保持动作。MuJoCo 还在预热后采样约 2 秒，`throughput` 记录实际物理步频、各相机产帧率和仿真秒数与墙钟秒数之比。比值接近 1 表示该时段接近实时，功能通过不保证满足部署性能要求。

离线用例见 `tests/test_acone_kinematics.py` 和 `tests/test_simulation_assets.py`。真实引擎小场景见 `tests/mujoco_engine_cases.py`。独立进程替身、租约、RC 拒绝恢复及 example 自链用例分别见 `test_simulation_session.py`、`test_simulation_images.py`、`test_connector_rejection.py` 和 `test_example_simulation.py`。替身只存在于测试目录。
