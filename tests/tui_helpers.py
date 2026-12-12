"""Terminal controller doubles, input, rendering and completion checks."""
import asyncio
import queue
import threading
import time
from concurrent.futures import Future

from robot_control.help_document import document


class FakeController:
    def __init__(self):
        self.events = queue.Queue()
        self.done = threading.Event()
        self.exit_code = 0
        self.commands = []
        self.completion_paths = []
        self.starts = 0

    def start(self):
        self.starts += 1

    def submit(self, line):
        self.commands.append(line)

    def completion_snapshot(self):
        instances = {}
        for path in self.completion_paths:
            words = path.split()
            if len(words) >= 3 and words[0] == 'policy':
                entry = instances.setdefault(words[1], {'commands': {}})
                if len(words) == 3 and words[2] not in ('config', 'retry'):
                    entry['commands'][words[2]] = {'args': [], 'help': words[2]}
        for name in getattr(getattr(self, 'policy_monitors', None), 'available', lambda: [])():
            instances.setdefault(name, {'commands': {}})
        snapshot = {'instances': instances, 'sources': list(instances), 'global_keys': getattr(self, 'global_keys', [])}
        if hasattr(self, 'pose_root'):
            snapshot['pose_root'] = str(self.pose_root)
        return snapshot

    def status(self):
        return {"state": "paused", "policy": "hold", "queue_remaining": 5,
                "in_flight": False, "generation": 2, "consumed": 3,
                "config_version": 1, "pending_config": None, "exit_code": 0}

    def _statusbar_snapshot(self):
        return {"state": "paused", "policy": "hold", "control_owner": "policy",
                "in_flight": False, "consumed": 3}


async def wait_completion(pilot, field, labels):
    deadline = asyncio.get_running_loop().time() + 3
    while True:
        result = field.completion_result
        if result is not None and result.text == field.value and {item.label for item in result.items} == set(labels):
            return
        assert asyncio.get_running_loop().time() < deadline, 'completion catalog did not converge'
        await pilot.pause(.03)


class RecordingController:
    def __init__(self):
        self.lines = []
        self.logs = []
        self.help_documents = []

    def submit(self, line):
        self.lines.append(line)
        return "ordinary-operation"

    def _emit_command(self, message, level="info", **metadata):
        self.logs.append((level, message))
        if 'help_document' in metadata:
            self.help_documents.append(metadata['help_document'])


class DeferredService:
    tools = ({"name": "send_command", "description": "Move arms.", "input_schema": {
        "properties": {"commands": {"type": "string"}, "wait": {"type": "boolean", "default": False}},
        "required": ["commands"],
    }},)

    def __init__(self):
        self.calls = []
        self.future = Future()

    def submit_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return self.future


async def eventually(pilot, predicate, timeout=3):
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, 'UI condition timed out'
        await pilot.pause(.02)


def rendered_characters(log, row):
    return [(char, segment.style) for segment in log.render_line(row) for char in segment.text]


async def settled(log, pilot):
    for _ in range(200):
        await pilot.pause(.01)
        if not log._dirty and not log._inflight:
            return
    raise AssertionError('background log formatter did not settle')


def point(log, x=3, y=0):
    return (log.gutter.left + x, log.gutter.top + y)


async def settle(pilot, predicate, timeout=3):
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        assert asyncio.get_running_loop().time() < deadline, 'input assistance condition timed out'
        await pilot.pause(.03)


def sample_help():
    return document(
        'Policy 参数帮助',
        '中文说明与字面量 [bold] 标签。',
        usage=['policy example-0 configure <key> <value>'],
        commands=[
            {'group': '观察', 'command': 'policy example-0 status', 'summary': '读取当前状态'},
            {'group': '配置', 'command': 'policy example-0 config', 'summary': '查看配置'},
        ],
        sections=[{'title': '执行影响', 'body': '仅更新当前实例；保留已提交动作。'}],
        parameters=[
            {'name': 'gain', 'type': 'number', 'required': False, 'default': 1,
             'description': '速度比例，修改后在下一次动作生效。'},
            {'name': '目标阈值', 'type': 'number', 'required': True, 'choices': [0.1, 0.5, 1],
             'description': '这是需要完整保留的中文参数说明，包含空格 alpha beta 和 [bold] 字面量，'
                            '即使终端变窄也不能截断或把软换行写进复制内容。'},
        ],
        examples=[{'title': 'JSON 示例', 'command': 'policy example-0 configure gain {"value": 1}'}],
    )
