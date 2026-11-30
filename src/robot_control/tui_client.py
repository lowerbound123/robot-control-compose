"""Local Textual process. Only the IPC worker reads or writes the control socket."""
from types import SimpleNamespace

from rc_policy_sdk.command_syntax import parse_command
from rich.text import Text

from .graphics import probe_graphics
from .log_tui import StructuredLog
from .secret_config import reject_secret_edit
from .terminal_commands import dispatch_panel
from .tui import RobotControlApp
from .tui_config import tui_settings
from .tui_queries import Queries


class DisplayController:
    def __init__(self, peer, initial):
        self.peer = peer
        self.queries = Queries(peer, initial)
        self.events = peer.events
        self.done = peer.done
        self.config = {'tui': initial['tui']}
        self.config_path = initial.get('config_path')
        self.outputs = initial.get('outputs')
        self.policy_monitors = DisplayMonitors(self)
        self.submissions = []
        self.receipt = None

    def __getattr__(self, name):
        return getattr(self.queries, name)

    def enqueue(self, method, **params):
        self.submissions.append(self.peer.request(method, **params))

    def submission_errors(self):
        outstanding, errors = [], []
        for future in self.submissions:
            if not future.done():
                outstanding.append(future)
                continue
            try:
                future.result()
            except Exception as exc:
                errors.append(str(exc))
        self.submissions = outstanding
        return errors

    def _statusbar_snapshot(self):
        return self.peer.state.get('status', {})

    @property
    def _shutdown_deadline(self):
        return self.peer.state.get('shutdown_deadline')

    @property
    def exit_code(self):
        return self.peer.state.get('exit_code', 0)

    def submit(self, line):
        self.enqueue('command', line=line)

    def _emit(self, message, level='info'):
        self.enqueue('emit', message=message, level=level)

    def manage_policy(self, action, policies=None, *, token=None):
        return self.peer.request('manage', action=action, policies=policies, token=token)

    def get_operation(self, submission):
        # The editor has at most one outstanding action and one receipt lookup.
        if not submission.done():
            return {'status': 'queued'}
        try:
            identity = submission.result()
            if self.receipt is None:
                self.receipt = self.peer.request('operation', identity=identity)
            if not self.receipt.done():
                return {'status': 'queued'}
            result = self.receipt.result()
        except Exception as exc:
            result = {'status': 'failed', 'error': str(exc)}
        self.receipt = None
        return result


class DisplayMonitors:
    def __init__(self, controller):
        self.controller = controller
        self.closed = False

    def snapshot(self):
        return self.controller.peer.state.get('monitors', {})

    def set_enabled(self, name, desired):
        self.controller.enqueue('set_monitor', name=name, desired=desired)

    def close(self, *, wait=False):
        if not self.closed and not self.controller.done.is_set():
            self.controller.enqueue('close_monitors')
        self.closed = True


class DisplayRouter:
    def __init__(self, controller, tools):
        self.controller = controller
        self.service = SimpleNamespace(tools=tools)

    @property
    def pending(self):
        return bool(self.controller.submissions)

    def close(self):
        # The parent closes/drains the real router before publishing terminal state.
        pass

    def submit(self, line):
        try:
            reject_secret_edit(line)
            parsed = parse_command(line)
        except (ValueError, PermissionError):
            self.controller.enqueue('interrupt')
            raise
        if parsed.kind in ('camera', 'monitor', 'policy_manage'):
            self.controller.enqueue('interrupt')
            return dispatch_panel(parsed, self.panel_handler, self.policy_manager_handler)
        self.controller.submit(line)


class DisplayApp(RobotControlApp):
    def refresh_controller(self):
        if self._ui_active and self.is_running:
            for message in self.controller.submission_errors():
                self.query_one(StructuredLog).write(Text(f'命令失败：{message}', style='red'))
        super().refresh_controller()


def run_display(peer, initial, *, headless=False):
    controller = DisplayController(peer, initial)
    settings = tui_settings(initial['tui'])
    graphics = probe_graphics(settings['camera']['protocol']) if not headless else None
    app = DisplayApp(controller, start_controller=False, router=DisplayRouter(controller, initial['tools']),
                     graphics=graphics)
    app.run(headless=headless)
    return app.return_code
