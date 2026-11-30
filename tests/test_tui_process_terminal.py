"""Send terminal bytes through the production display child and private links."""
from concurrent.futures import ThreadPoolExecutor
import fcntl
import os
from pathlib import Path
import pty
import select
import struct
import subprocess
import termios
import time
from types import SimpleNamespace

from robot_control import tui_process
from robot_control.terminal_commands import TerminalCommandRouter
from test_controller import setup_controller
from test_mcp_local import local_service


def test_pty_take_return_status_and_orderly_exit(local_service, monkeypatch):
    rc, _, service = local_service
    router = TerminalCommandRouter(rc, service)
    received = []
    submit = router.submit

    def observe_submission(line):
        result = submit(line)
        received.append(line)
        return result

    monkeypatch.setattr(router, 'submit', observe_submission)
    root = Path(__file__).resolve().parents[1]
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', 36, 112, 0, 0))
    env = dict(os.environ, TERM='xterm-256color', PYTHONPATH=os.pathsep.join(
        str(root / directory) for directory in ('src', 'packages/policy-sdk/src', 'packages/connector-sdk/src')))
    monkeypatch.setenv('PYTHONPATH', env['PYTHONPATH'])

    def with_pty(argv, **kwargs):
        return subprocess.Popen(argv, stdin=slave, stdout=slave, stderr=slave, env=env, **kwargs)

    monkeypatch.setattr(tui_process, 'subprocess',
                        SimpleNamespace(Popen=with_pty, TimeoutExpired=subprocess.TimeoutExpired))
    output = bytearray()
    with ThreadPoolExecutor(max_workers=1) as pool:
        run = pool.submit(tui_process.run_tui_process, rc, router)

        def wait_for(condition):
            deadline = time.monotonic() + 12
            while not condition():
                if run.done():
                    run.result()
                    assert condition(), output[-1600:]
                    return
                assert time.monotonic() < deadline, output[-1600:]
                if select.select([master], [], [], .05)[0]:
                    output.extend(os.read(master, 65536))

        try:
            wait_for(lambda: b'Ctrl+C exit' in output)
            os.write(master, b'mcp take\r')
            wait_for(lambda: rc.control_owner == 'mcp')
            os.write(master, b'status\r')
            wait_for(lambda: 'status' in received)
            os.write(master, b'mcp return\r')
            wait_for(lambda: rc.control_owner == 'policy')
            os.write(master, b'exit\r')
            wait_for(run.done)
            run.result()
            assert received == ['mcp take', 'status', 'mcp return', 'exit']
            assert rc.done.is_set() and rc.exit_code == 0
            assert any('安全退出完成' in entry['message'] for entry in rc.read_events()['events'])
        finally:
            rc.submit('exit')
            os.close(master)
            os.close(slave)
            router.close()
