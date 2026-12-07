# ARX 厂商工作区备份

完整的 `arx_x5_ws/` 是用户提供的本地工作区备份，含驱动、预编译库、URDF、网格和已有的第三方声明。本地保留原文件；Git 忽略整个备份。公开树只包含本说明。备份中的部分相机网格和 URDF 增量还缺少可复核的分发授权。

ACOne 构建使用 `ros_ws/src/arx5_arm_msg`。其中 `RobotCmd.msg` 和 `RobotStatus.msg` 与 ARX_X5 固定提交的 ROS 2 定义逐字节一致，本项目补齐消息包的构建依赖。LIFT2 使用 `ros_ws/lift2/arm_control` 中与公开 R5 固定提交一致的三份 ROS 1 定义。两组消息均随包附有 ARXrobotics 的 BSD-3-Clause 文本。[ARX_X5 消息](https://github.com/ARXroboticsX/ARX_X5/tree/c78328785ea23a81d908e1dcc551eca992f2f1e9/ROS2/X5_ws/src/arxmsgros2/arx5_arm_msg) · [ARX_X5 许可](https://github.com/ARXroboticsX/ARX_X5/blob/c78328785ea23a81d908e1dcc551eca992f2f1e9/LICENSE) · [LIFT2 消息来源](../ros_ws/lift2/arm_control/SOURCE.md)

connector 镜像只构建消息。真机驱动由操作方另行准备和启动，模拟器使用项目自己的 ROS 消息及测试包。
