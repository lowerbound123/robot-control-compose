"""Private TUI streams and process cleanup without any robot hardware."""
from contextlib import ExitStack
import os
from pathlib import Path
from queue import Queue
import signal
import socket
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from robot_control.terminal_commands import TerminalCommandRouter
from robot_control.tui_ipc import DisplayPeer, Link
from robot_control.tui_process import TerminalSession, run_tui_process


class Controller:
    def __init__(self, directory):
        self.config = {'tui': {}}
        self.config_path = directory / 'rc.yaml'
        self.outputs = directory
        self.registry = SimpleNamespace(directory=directory)
        self.events = Queue()
        self.done = threading.Event()
        self._stop = threading.Event()
        self._shutdown_deadline = None
        self.exit_code = 0
        self.robot = SimpleNamespace(generation=1)
        self.policy_monitors = SimpleNamespace(snapshot=lambda: {})
        self.lines = []

    def submit(self, line):
        self.lines.append(line)
        self.events.put({'message': line})
        if line == 'exit':
            self._stop.set()
            self._shutdown_deadline = time.monotonic() + 2
            self.done.set()

    def _statusbar_snapshot(self):
        return dict(state='paused')

    def interrupt_tui_batches(self):
        pass


def test_commands_and_final_logs_flow_while_a_query_is_stalled(tmp_path):
    rc = Controller(tmp_path)
    started, release = threading.Event(), threading.Event()

    def delayed():
        started.set()
        release.wait(5)
        raise OSError('sensor unavailable')

    rc.monitor_snapshot = delayed
    with ExitStack() as stack:
        parents, children = [], []
        for _ in range(3):
            a, b = socket.socketpair()
            for sock, ends in ((a, parents), (b, children)):
                link = Link(sock)
                stack.callback(link.close)
                ends.append(link)
        server = TerminalSession(rc, TerminalCommandRouter(rc), parents, headless=True)
        stack.callback(server.close)
        peer = DisplayPeer(*children)
        stack.callback(peer.close)
        server.start()
        assert peer.start()['headless']
        pending = peer.request('query_monitor')
        try:
            assert started.wait(3)
            peer.request('command', line='status').result(2)
            assert rc.lines == ['status'] and not pending.done()
            release.set()
            with pytest.raises(RuntimeError, match='sensor unavailable'):
                pending.result(2)
            # An application OSError doesn't close the socket or cancel another command.
            rc.events.put({'seq': 99, 'message': 'a\nb', 'copy_json': '原样'})
            peer.request('command', line='exit').result(2)
            assert peer.done.wait(2)
            assert peer.events.get(timeout=1) == {'message': 'status'}
            assert peer.events.get(timeout=1)['copy_json'] == '原样'
            assert peer.events.get(timeout=1) == {'message': 'exit'}
            assert peer.error is None
        finally:
            release.set()


def test_actual_display_exits_with_controller_and_restores_all_channels(tmp_path, monkeypatch):
    # A pytest pythonpath entry isn't automatically propagated to a fresh interpreter.
    monkeypatch.setenv('PYTHONPATH', os.pathsep.join(str(Path(x).resolve()) for x in sys.path if x))
    rc = Controller(tmp_path)
    rc.exit_code = 4
    rc._stop.set()
    rc.done.set()
    rc._shutdown_deadline = time.monotonic() + 12
    rc.events.put({'message': 'final response', 'level': 'info'})
    run_tui_process(rc, TerminalCommandRouter(rc), headless=True)
    assert rc.events.empty()
    assert rc.exit_code == 4


def test_unresponsive_display_is_killed_and_reaped_at_rc_deadline(tmp_path, monkeypatch):
    rc = Controller(tmp_path)
    rc._stop.set()
    rc.done.set()
    rc._shutdown_deadline = time.monotonic() + .4
    children = []
    popen = subprocess.Popen

    def hung_process(args, **kwargs):
        child = popen([sys.executable, '-c', 'import time; time.sleep(60)'], **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(subprocess, 'Popen', hung_process)
    with pytest.raises(TimeoutError, match='退出期限'):
        run_tui_process(rc, TerminalCommandRouter(rc), headless=True)
    assert time.monotonic() - rc._shutdown_deadline < 1.5
    assert children[0].returncode == -signal.SIGKILL


@pytest.mark.parametrize('signum', (signal.SIGINT, signal.SIGTERM))
def test_signal_before_child_handshake_uses_normal_exit(tmp_path, monkeypatch, signum):
    monkeypatch.setenv('PYTHONPATH', os.pathsep.join(str(Path(x).resolve()) for x in sys.path if x))
    rc = Controller(tmp_path)
    popen = subprocess.Popen
    display = TerminalSession._display

    def signal_immediately(*args, **kwargs):
        child = popen(*args, **kwargs)
        os.kill(child.pid, signum)
        return child

    def deferred_handshake(session):
        # The initial display frame depends on the *child's* signal handler
        # submitting exit over the command lane. This also covers delayed UI init.
        assert rc.done.wait(4)
        display(session)

    monkeypatch.setattr(subprocess, 'Popen', signal_immediately)
    monkeypatch.setattr(TerminalSession, '_display', deferred_handshake)
    run_tui_process(rc, TerminalCommandRouter(rc), headless=True)
    assert rc.lines == ['exit']


def test_surrogateescaped_log_roundtrips():
    a, b = socket.socketpair()
    with ExitStack() as stack:
        source, target = Link(a), Link(b)
        stack.callback(source.close)
        stack.callback(target.close)
        event = {'message': '文件名 ' + chr(0xdca1) + '\n'}
        source.send(event)
        assert target.receive() == event


def test_cli_reports_preview_cleanup_timeout_after_child_exit(tmp_path, monkeypatch):
    from robot_control import cli

    rc = Controller(tmp_path)
    rc.start = lambda: None
    rc._shutdown_deadline = time.monotonic() + 1.
    rc._stop.set()
    rc.done.set()
    release = threading.Event()

    def start_with_blocked_publisher(session):
        def blocked():
            with session.reads._lock:
                entered.set()
                release.wait(3)
        entered = threading.Event()
        threading.Thread(target=blocked, daemon=True).start()
        assert entered.wait(1)

    service = SimpleNamespace(settings={}, tools=[], url='local', bind=lambda: None,
                              start=lambda: None, close=lambda: None)
    monkeypatch.setattr(cli, 'make_controller', lambda _: rc)
    monkeypatch.setattr(cli, 'make_mcp_service', lambda *_: service)
    monkeypatch.setattr(TerminalSession, 'start', start_with_blocked_publisher)
    popen = subprocess.Popen
    monkeypatch.setattr(subprocess, 'Popen', lambda args, **kw: popen([sys.executable, '-c', 'pass'], **kw))
    try:
        assert cli.main([]) == 1
        assert time.monotonic() - rc._shutdown_deadline < .5
    finally:
        release.set()
