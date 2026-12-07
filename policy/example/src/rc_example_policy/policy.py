"""完整的类接口示例：直接调用、服务、观测、命令及显式控制结果。"""
import copy
import shlex
from collections.abc import Mapping
import json
import platform
import threading
import time
import uuid
from rc_policy_sdk import (BasePolicy, PolicyCapabilities, ActionChunk, PauseRequest,
                           FinishRequest, PolicyEvent, Table, TableOutput,
                           UnsupportedCapabilityError)
_MODULE_ID = uuid.uuid4().hex

def _chunk_size(value):
    if type(value) is not int or not 1 <= value <= 256:
        raise ValueError("params.chunk_size 必须是 1 到 256 之间的整数")
    return value


def _validate_config(config):
    """初始化和热更新前验证；不要在这里修改传入的配置。"""
    params = config["params"]
    if not isinstance(params["message"], str):
        raise ValueError("params.message 必须是字符串")
    interval = params["log_every_n_calls"]
    if type(interval) is not int or interval <= 0:
        raise ValueError("params.log_every_n_calls 必须是正整数")
    if type(params.get("table_logs", False)) is not bool:
        raise ValueError("params.table_logs 必须是布尔值")
    if type(params.get("emit_events", False)) is not bool:
        raise ValueError("params.emit_events 必须是布尔值")
    token = params.get("reset_token", 0)
    if type(token) is not int or token < 0:
        raise ValueError("params.reset_token 必须是非负整数")
    _chunk_size(params.get("chunk_size", 1))  # 旧的本机 manifest 仍可运行。
    delay = params.get("inference_delay_s", 0)
    if type(delay) not in (int, float) or not 0 <= delay <= 5:
        raise ValueError("params.inference_delay_s 必须在 0 到 5 秒之间")
    if not isinstance(params.get("reader_url", ""), str):
        raise ValueError("params.reader_url 必须是字符串")
    if config["execution"]["control_mode"] not in ("qpos", "epos", "mixed"):
        raise ValueError("execution.control_mode 必须是 qpos、epos 或 mixed")


def _empty_stats():
    return {
        "calls": 0,
        "observations": 0,
        "last_callback": "none",
        "observation_id": "",
        "consumed_actions": 0,
        "control_epoch": 0,
        "config_version": 0,
        "image_count": 0,
        "images": "{}",
    }


def _stats_table(snapshot, phase):
    """原始 JSON 与展示表分开；图片行只来自已脱离共享映射的摘要。"""
    cameras = json.loads(snapshot["images"])
    return TableOutput(result=snapshot, tables=[
        Table(title=f"{snapshot['instance']} {phase}",
              columns=["实例", "Python", "推理次数", "观测次数", "已释放"],
              rows=[[snapshot["instance"], snapshot["python"], snapshot["calls"],
                     snapshot["observations"], bool(snapshot["released"])]]),
        Table(title="观测与执行",
              columns=["回调", "观测ID", "配置版本", "控制代次", "已消费动作", "图像数", "消息"],
              rows=[[snapshot[key] for key in ("last_callback", "observation_id", "config_version",
                     "control_epoch", "consumed_actions", "image_count", "message")]]),
        Table(title="只读图像", columns=["相机", "尺寸", "类型", "时间戳", "只读", "采样"],
              rows=[[name, item["shape"], item["dtype"], item["timestamp"], item["readonly"], item["sample"]]
                    for name, item in cameras.items()]),
    ])


def _configuration_value(raw):
    """This policy accepts JSON values and bare or single-quoted text."""
    try:
        return json.loads(raw)
    except ValueError:
        if raw.startswith("'"):
            words = shlex.split(raw)
            if len(words) != 1:
                raise ValueError("configuration value must be one quoted string")
            return words[0]
        if raw.startswith(('"', '[', '{')):
            raise ValueError("invalid JSON configuration value") from None
        return raw

class ExamplePolicy(BasePolicy):
    capabilities = PolicyCapabilities(observe=True, monitor=True, configure=True)

    def __init__(self, *, reader_factory=None):
        self.lock = threading.Lock()
        self.reader = None
        self.released = False
        self._reader_factory = reader_factory

    def validate_config(self, candidate, *, policy_root):
        _validate_config(candidate)

    def initialize(self, config, *, services):
        super().initialize(config, services=services)
        self.validate_config(config, policy_root=services.policy_root)
        self.stats = _empty_stats()
        self.python = platform.python_version()
        self.context_id = services.identity.context_id
        self.pending_result = None
        if config['params'].get('reader_url'):
            if not services.image_leases.supported:
                raise UnsupportedCapabilityError('reader_url requires external image lease services')
            factory = self._reader_factory
            if factory is None:
                from .remote_reader import RemoteReader
                factory = RemoteReader
            self.reader = factory(config['params']['reader_url'], services.image_leases)
        if config['params'].get('table_logs', False):
            services.logs.log_table(_stats_table(self.monitor(), 'initialize'))

    def close(self):
        with self.lock:
            if self.released:
                return
            self.released = True
        # Reader leases require external ACK or process-exit proof, never a disconnect.
        self.reader = None
        super().close()

    def _record(self, images, call, callback):
        # 在线与离线均从 metadata 读取采集时间，只保留标量摘要。
        summaries = {}
        for name, image in images.items():
            summaries[name] = {
                "shape": list(image.shape),
                "dtype": str(image.dtype),
                "timestamp": float(images.metadata[name].timestamp),
                "readonly": not image.flags.writeable,
                "sample": str(image.flat[0]),
            }
        # monitor 仅接受标量，因此将多相机摘要编码为字符串；没有保存图像视图。
        image_summary = json.dumps(summaries, ensure_ascii=False)
        with self.lock:
            stats = self.stats
            counter = "calls" if callback == "policy" else "observations"
            stats[counter] += 1
            stats.update(
                last_callback=callback,
                observation_id=str(call.observation_id),
                consumed_actions=int(call.consumed_actions),
                control_epoch=int(call.control_epoch),
                config_version=int(call.config_version),
                image_count=len(summaries),
                images=image_summary,
            )
            params = self.policy_config["params"]
            count, interval = stats[counter], params["log_every_n_calls"]
            snapshot = (self._snapshot() if params.get("table_logs", False) and count % interval == 0
                        else None)
            return count, params["message"], interval, snapshot

    def step(self, state, action_chunk, images, *, call):
        """只有这条推理回调可以登记控制请求；是否消费或丢弃动作由 RC 决定。"""
        config = self.policy_config
        control = None
        with self.lock:
            request = self.pending_result
            self.pending_result = None
        (calls, message, interval, snapshot) = self._record(images, call, 'policy')
        if calls % interval == 0:
            print(f'example policy #{calls}：{message}', flush=True)
            if config['params'].get('emit_events', False):
                self.services.events.emit(PolicyEvent(1, 'example', 'sampled_call', None, 'info', {'calls': calls, 'observation_id': call.observation_id}))
        if snapshot is not None:
            self.services.logs.log_table(_stats_table(snapshot, 'policy'))
        delay = config['params'].get('inference_delay_s', 0)
        if delay:
            time.sleep(delay)
        if self.reader is not None:
            self.reader.read(self.services.image_leases, self.services.image_leases.descriptors(images))
        if request is not None:
            (outcome, reason) = request
            if outcome == 'pause':
                control = PauseRequest(reason)
            elif outcome == 'fault':
                raise RuntimeError(reason)
            else:
                control = FinishRequest(reason, outcome=outcome)
        frames = action_chunk.actions if isinstance(action_chunk, ActionChunk) else action_chunk['actions'] if isinstance(action_chunk, Mapping) else action_chunk
        if len(frames) > 0:
            return self.make_result(action_chunk, control=control)
        mode = config['execution']['control_mode']
        size = config['params'].get('chunk_size', 1)
        if mode == 'mixed':
            modes = [('qpos', 'epos')[i % 2] for i in range(size)]
            return self.make_result({'actions': [list(state['qpos' if m == 'qpos' else 'eef']) for m in modes], 'modes': modes}, control=control)
        return self.make_result([list(state['qpos' if mode == 'qpos' else 'eef']) for _ in range(size)], control=control)

    def wants_observations(self):
        """SDK 在初始化时查询能力；本例始终订阅额外观测。"""
        return True

    def observe(self, state, images, *, call):
        """可与推理并发的观测回调；只记录摘要，不产生动作。"""
        _, _, _, snapshot = self._record(images, call, "observe")
        if snapshot is not None:
            self.services.logs.log_table(_stats_table(snapshot, "observe"))

    def _snapshot(self):
        """调用者持有 实例锁；诊断副本不保留图像或可变统计引用。"""
        params = self.policy_config["params"]
        return {
            **self.stats,
            "message": params["message"],
            "log_every_n_calls": params["log_every_n_calls"],
            "chunk_size": params.get("chunk_size", 1),
            "inference_delay_s": params.get("inference_delay_s", 0),
            "instance": self.policy_config.get("id", "example"),
            "python": self.python,
            "module_id": _MODULE_ID,
            "context_id": self.context_id,
            "released": int(self.released),
        }

    def monitor(self):
        """快速只读快照：无图像、网络、模型或控制 I/O，只返回内建标量。"""
        with self.lock:
            return self._snapshot()

    def example(self):
        """manifest 注册的同名无参数命令；返回值由框架作为 JSON 显示。"""
        return self.monitor()

    def table_stats(self):
        """显式表格命令；业务返回值与 example() 的完整统计快照相同。"""
        return _stats_table(self.monitor(), "统计")

    def next_result(self, outcome, message):
        """将意图留给下一次 step 返回，reset 会清除待处理意图。"""
        if outcome not in ("pause", "completed", "terminated", "fault"):
            raise ValueError("结果必须是 pause、completed、terminated 或 fault")
        with self.lock:
            if self.pending_result is not None:
                raise ValueError("已有等待推理的结果")
            self.pending_result = (outcome, message)
        return {"queued": outcome}

    def set_chunk_size(self, size):
        """同一冷字段补丁可由 manifest 声明不同的初始化范围。"""
        return {"params.chunk_size": _chunk_size(size)}

    def set_message(self, message):
        """返回热补丁；由 RC/SDK 确认后更新原配置引用。"""
        if not isinstance(message, str):
            raise ValueError('message must be a string')
        return {'params.message': message}

    def reinitialize(self):
        """保留当前配置，在本进程创建新 实例。"""
        return {}

    def shared_read(self):
        version, snapshot = self.services.globals.snapshot()
        return {"version": version, "value": snapshot.get("example_note")}

    def shared_write(self, message, version):
        """只更新示例自己的键；其他写者已提交时，冲突会原样回报给调用者。"""
        return self.services.globals.patch({"example_note": message}, expected_version=version)

    def reset(self):
        """SDK 已等待在途回调结束；清除统计和待发请求，不替换 config 或锁。"""
        with self.lock:
            self.stats = _empty_stats()
            self.pending_result = None
        print("example reset：统计已清空", flush=True)

    def configure(self, config, key, value, callback):
        """Validate a detached candidate; the SDK applies lifecycle work after return."""
        allowed_params = {'message', 'log_every_n_calls', 'table_logs', 'emit_events', 'chunk_size', 'inference_delay_s', 'reader_url', 'reset_token'}
        execution_fields = {'mode', 'call_every_actions', 'control_mode', 'tui_command_workers'}
        section, separator, leaf = key.partition('.')
        if (not separator or (section == 'params' and leaf not in allowed_params)
                or (section == 'execution' and leaf not in execution_fields)
                or section not in ('params', 'execution')):
            raise ValueError(f"unsupported configuration key: {key}")
        candidate = copy.deepcopy(config)
        candidate.setdefault(section, {})[leaf] = _configuration_value(value)
        execution = candidate['execution']
        for field in ('call_every_actions', 'tui_command_workers'):
            count = execution.get(field, 4 if field == 'tui_command_workers' else 1)
            if type(count) is not int or count <= 0:
                raise ValueError(f'execution.{field} must be a positive integer')
        if execution.get('control_mode') not in ('qpos', 'epos', 'mixed'):
            raise ValueError('execution.control_mode must be qpos, epos or mixed')
        _validate_config(candidate)

        effect = ('reinitialize' if key in {'params.chunk_size', 'params.reader_url',
                                         'execution.control_mode', 'execution.tui_command_workers'}
                  else 'reset' if key == 'params.reset_token' else None)
        config.setdefault(section, {})[leaf] = candidate[section][leaf]
        if effect is not None:
            callback(effect)
