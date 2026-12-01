# 百工 A2 · LIFT2

使用 LIFT2 对应的 A2 路由，在本目录的私有 `model.json` 填写网关、路由 ID、已注册的机器人 ID 和 Key。运行 `./setup.sh --policies sage_maas_lift2` 准备客户端镜像，然后在 TUI 输入 `policy switch sage_maas_lift2`。

要改用另一份 LIFT2 配置，在 TUI 输入 `policy sage_maas_lift2 switch-model profiles/alternate.json`。相对路径从本来源目录解析，切换成功后保持暂停。可用 `policy sage_maas_lift2 config save` 保存选中的路径。

本来源握手声明 `arx_lift2`。模型卡单列夹爪时，左右开度分别映射到本机的合、开位置，模板默认 0 和 4.9。合并 14 列路由使用模型卡约定的原生坐标。补块、异步回包融合、切换任务和现场参数详见[百工 A2 策略说明](../sage_maas/README.md)。
