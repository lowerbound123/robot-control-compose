"""RC owns the robot and terminal commands; a child interpreter owns the TTY."""
from contextlib import ExitStack
import os
from pathlib import Path
from queue import Empty, Full, Queue
import signal
import socket
import subprocess
import sys
import threading
import time

from .tui_ipc import DisplayPeer, Link


_EXIT_SIGNALS = {signal.SIGINT, signal.SIGTERM}


def _respond(link, handle, request):
    number, method, params = request
    try:
        result = handle(method, params)
    except Exception as exc:
        link.send([number, str(exc), None])
        return
    try:
        link.send([number, None, result])
    except (TypeError, ValueError) as exc:
        link.send([number, str(exc), None])


class TerminalSession:
    def __init__(self, controller, router, links, *, headless):
        from .tui_actions import TuiActions
        from .tui_queries import ParentQueries

        self.rc = controller
        self.router = router
        self.display, self.commands, self.queries = links
        self.actions = TuiActions(controller, router)
        self.reads = ParentQueries(controller)
        self.jobs = Queue(maxsize=32)
        self.stop = threading.Event()
        self.disconnected = threading.Event()
        self.finished = threading.Event()
        self.error = None
        self.headless = headless

    def start(self):
        for name, target in [('state', self._display), ('commands', self._commands),
                             ('queries', self._queries), *[('read', self._read) for _ in range(4)]]:
            threading.Thread(target=self._serve, args=(target,), name='tui-parent-' + name,
                             daemon=True).start()

    def _serve(self, target):
        try:
            target()
        except (OSError, EOFError):
            self.disconnected.set()
        except Exception as exc:
            self.error = exc
            self.disconnected.set()

    def _commands(self):
        while not self.stop.is_set():
            _respond(self.commands, self.actions.handle, self.commands.receive())

    def _queries(self):
        while not self.stop.is_set():
            request = self.queries.receive()
            try:
                self.jobs.put_nowait(request)
            except Full:
                self.queries.send([request[0], '终端后台查询繁忙', None])

    def _read(self):
        while not self.stop.is_set():
            try:
                request = self.jobs.get(timeout=.1)
            except Empty:
                continue
            _respond(self.queries, self.reads.handle, request)

    def _display(self):
        rc = self.rc
        tools = self.router.service.tools if self.router.service is not None else ()
        self.display.send(dict(config_path=str(Path(rc.config_path).resolve()), outputs=str(rc.outputs.resolve()),
                               policy_directory=str(rc.registry.directory.resolve()),
                               policy_sources={k: str(v.client_directory) for k, v in rc.registry.external_sources.items()},
                               tui=rc.config.get('tui'),
                               tools=[tool['name'] for tool in tools], headless=self.headless))
        closed_router = False
        while not self.stop.is_set():
            if rc.done.is_set() and not closed_router:
                self.router.close()
                closed_router = True
            # A pending future may emit its last log before removing itself from pending.
            drained = closed_router and not self.router.pending
            events = []
            text_size = 0
            for _ in range(256):
                try:
                    event = rc.events.get_nowait()
                except Empty:
                    break
                events.append(event)
                text_size += len(event.get('message', ''))
                if text_size >= 256 * 1024:
                    break
            state = dict(status=rc._statusbar_snapshot(), monitors=rc.policy_monitors.snapshot(),
                         generation=getattr(rc.robot, 'generation', 0),
                         shutdown_deadline=rc._shutdown_deadline, exit_code=rc.exit_code)
            final = drained and rc.events.empty()
            self.display.send([state, events, final])
            if final:
                self.finished.set()
                return
            if not drained or not events:
                self.stop.wait(.05)

    def disconnect(self):
        self.stop.set()
        for link in (self.display, self.commands, self.queries):
            link.shutdown()

    def close(self):
        self.disconnect()
        # The owner has waited for the terminal PID, including all its reader threads.
        deadline = self.rc._shutdown_deadline
        if deadline is None:
            deadline = time.monotonic() + self.rc.config.get('timeouts', {}).get('shutdown_s', 115)
        self.reads.close(deadline)


def _restore_tty(saved, *, interrupted):
    if saved is not None:
        import termios
        try:
            termios.tcsetattr(sys.stdin.fileno(), termios.TCSANOW, saved)
            if interrupted and sys.stdout.isatty():
                # SIGKILL bypasses Textual's exit from alternate screen and mouse mode.
                sys.stdout.write('\x1b[?2004l\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l'
                                 '\x1b[?1004l\x1b[?7h\x1b[<u\x1b[?1049l\x1b[?25h')
                sys.stdout.flush()
        except (OSError, termios.error):
            pass


def run_tui_process(controller, router, *, headless=False):
    """Run in the controller's main thread under its normal signal/cleanup handlers."""
    saved = None
    if sys.stdin.isatty() and not headless:
        import termios
        saved = termios.tcgetattr(sys.stdin.fileno())
    with ExitStack() as parents, ExitStack() as children:
        links, fds = [], []
        for _ in range(3):
            parent, child = socket.socketpair()
            link = Link(parent)
            parents.callback(link.close)
            links.append(link)
            children.enter_context(child)
            fds.append(child.fileno())
        session = TerminalSession(controller, router, links, headless=headless)
        # Defer foreground signals across exec and interpreter startup until the
        # child's command handler exists. Restore the parent's mask immediately.
        previous_mask = signal.pthread_sigmask(signal.SIG_BLOCK, _EXIT_SIGNALS)
        try:
            process = subprocess.Popen([sys.executable, '-m', 'robot_control.tui_process', *map(str, fds)],
                                       pass_fds=fds)
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, previous_mask)
        children.close()
        try:
            session.start()
            while process.poll() is None:
                if session.disconnected.is_set() and not session.stop.is_set():
                    # Wake all blocked readers, including queries, if a single
                    # lane failed. A lost terminal follows normal RC shutdown.
                    session.disconnect()
                    if not controller._stop.is_set() and not controller.done.is_set():
                        controller.submit('exit')
                deadline = controller._shutdown_deadline
                wait_for = .05 if deadline is None else min(.05, deadline - time.monotonic())
                if wait_for <= 0:
                    raise TimeoutError('本地终端超过退出期限')
                try:
                    process.wait(timeout=wait_for)
                except subprocess.TimeoutExpired:
                    pass
            expected = controller.exit_code if session.finished.is_set() else 0
            if process.returncode != expected or session.error is not None:
                raise RuntimeError(f'本地终端退出异常 ({process.returncode}): {session.error or ""}')
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
            try:
                _restore_tty(saved, interrupted=process.returncode < 0)
                if not controller._stop.is_set() and not controller.done.is_set():
                    controller.submit('exit')
            finally:
                session.close()


def _child(fds):
    # The inherited channels are private capabilities. Never pass them to descendants.
    with ExitStack() as stack:
        links = []
        for fd in fds:
            os.set_inheritable(fd, False)
            link = Link(socket.socket(fileno=fd))
            links.append(link)
            stack.callback(link.close)
        peer = DisplayPeer(*links)
        try:
            def request_exit(signum, frame):
                peer.request('command', line='exit')
            signal.signal(signal.SIGINT, request_exit)
            signal.signal(signal.SIGTERM, request_exit)
            signal.pthread_sigmask(signal.SIG_UNBLOCK, _EXIT_SIGNALS)
            initial = peer.start()
            from .tui_client import run_display
            result = run_display(peer, initial, headless=initial['headless'])
            if peer.error is not None:
                raise ConnectionError('与 RC 的本地终端连接中断') from peer.error
            if not peer.done.is_set():
                peer.request('command', line='exit').result()
            return result or 0
        finally:
            peer.close()


if __name__ == '__main__':
    raise SystemExit(_child([int(arg) for arg in sys.argv[1:]]))
