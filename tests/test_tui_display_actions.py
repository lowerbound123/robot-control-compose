"""Exercise displayed command submissions with separately delivered parent replies."""
import asyncio
from concurrent.futures import Future
from queue import Queue
from threading import Event

from robot_control.terminal_commands import TerminalCommandRouter
from robot_control.tui_actions import TuiActions
from robot_control.tui_client import DisplayApp, DisplayController, DisplayRouter
from robot_control.tui import CommandInput
from robot_control.log_tui import StructuredLog
from test_controller import ready, setup_controller
from test_terminal_commands import DeferredService


class QueuedPeer:
    def __init__(self):
        self.events, self.done, self.state = Queue(), Event(), {}
        self.requests = Queue()

    def request(self, method, **params):
        future = Future()
        if method == 'query_sources':
            future.set_result([])
        elif method == 'query_completion':
            future.set_result({'instances': {}, 'sources': []})
        else:
            self.requests.put((method, params, future))
        return future

    def dispatch(self, actions, expected):
        method, params, response = self.requests.get_nowait()
        assert method == expected
        try:
            response.set_result(actions.handle(method, params))
        except Exception as exc:
            response.set_exception(exc)
        return params


def test_typed_panel_invalid_and_parent_commands(setup_controller):
    asyncio.run(_typed_commands(setup_controller))


async def _typed_commands(setup_controller):
    rc, _, _ = setup_controller
    ready(rc)
    peer, service = QueuedPeer(), DeferredService()
    parent_router = TerminalCommandRouter(rc, service)
    actions = TuiActions(rc, parent_router)
    display = DisplayController(peer, {'tui': {}})
    app = DisplayApp(display, start_controller=False, router=DisplayRouter(display, ['state']))
    async with app.run_test(size=(100, 30)) as pilot:
        field = app.query_one(CommandInput)
        async def enter(line):
            field.value = line
            await pilot.press('enter')

        try:
            for line in ('global set api_key "must-stay-private"', 'camera hide'):
                await enter(line)
                with rc._lock:
                    identity = rc.submit_tui_batch('policy first config set params.value 9')
                    assert peer.dispatch(actions, 'interrupt') == {}
                    assert rc.get_operation(identity)['status'] == 'cancelled'
            assert rc.query('policy first config show')['params']['value'] == 1
            assert 'must-stay-private' not in repr(app.query_one(StructuredLog).records)

            await enter('mcp state')
            await enter('status')
            await enter('monitor missing')
            await enter('exit')
            assert peer.dispatch(actions, 'command') == {'line': 'mcp state'}
            assert service.calls == [('state', {})] and parent_router.pending
            assert peer.dispatch(actions, 'command') == {'line': 'status'}
            peer.dispatch(actions, 'interrupt')
            assert peer.dispatch(actions, 'set_monitor') == {'name': 'missing', 'desired': None}
            assert peer.dispatch(actions, 'command') == {'line': 'exit'}
            peer.dispatch(actions, 'close_monitors')
            assert app.is_running and app.exit_requested
            assert rc.done.wait(3)
            service.future.set_exception(RuntimeError('MCP error after exit'))
            assert not parent_router.pending
            while not rc.events.empty():
                peer.events.put(rc.events.get_nowait())
            await pilot.pause(.15)
            output = '\n'.join(record.message for record in app.query_one(StructuredLog).records.values())
            assert 'MCP error after exit' in output and '命令失败' in output and 'missing' in output
            peer.done.set()
            await pilot.pause(.15)
            assert not app.is_running
        finally:
            parent_router.close()


def test_editor_admission_and_receipt_arrive_separately_across_takeover(setup_controller):
    rc, _, _ = setup_controller
    ready(rc)
    peer = QueuedPeer()
    display = DisplayController(peer, {'tui': {}})
    actions = TuiActions(rc, TerminalCommandRouter(rc))
    open_request = display.manage_policy('open')
    assert display.get_operation(open_request) == {'status': 'queued'}
    assert peer.dispatch(actions, 'manage')['token'] is None
    assert rc.wait_operation(open_request.result(), 3)['status'] == 'succeeded'
    assert display.get_operation(open_request) == {'status': 'queued'}
    assert display.get_operation(open_request) == {'status': 'queued'}
    assert peer.dispatch(actions, 'operation')['identity'] == open_request.result()
    token = display.get_operation(open_request)['result']['token']
    assert peer.requests.empty()
    assert rc.wait_operation(rc.submit_control('take'), 3)['status'] == 'succeeded'
    apply_request = display.manage_policy('apply', ['first'], token=token)
    assert peer.dispatch(actions, 'manage') == {'action': 'apply', 'policies': ['first'], 'token': token}
    receipt = display.get_operation(apply_request)
    assert receipt['status'] == 'failed' and receipt['error']
    assert rc.control_owner == 'mcp' and peer.requests.empty()


def test_close_while_open_receipt_is_in_transit_releases_new_token(setup_controller):
    asyncio.run(_close_before_token(setup_controller[0]))


async def _close_before_token(rc):
    ready(rc)
    peer = QueuedPeer()
    display = DisplayController(peer, {'tui': {}})
    actions = TuiActions(rc, TerminalCommandRouter(rc))
    app = DisplayApp(display, start_controller=False, router=DisplayRouter(display, []))
    async with app.run_test() as pilot:
        app.router.submit('policy manage')
        peer.dispatch(actions, 'interrupt')
        peer.dispatch(actions, 'manage')
        app.router.submit('policy manage close')
        peer.dispatch(actions, 'interrupt')
        panel = app.query_one('#policy-manager')
        assert not panel.display
        for _ in range(50):
            await pilot.pause(.05)
            if not peer.requests.empty():
                method, params, response = peer.requests.get_nowait()
                response.set_result(actions.handle(method, params))
                if method == 'manage':
                    assert params['action'] == 'close' and params['token'] is not None
                    break
                assert method == 'operation'
        else:
            raise AssertionError('late editor token was never closed')
        assert not rc._edit_active and not panel.display
        peer.done.set()
        await pilot.pause(.12)
