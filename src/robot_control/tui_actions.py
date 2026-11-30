"""Controller-side dispatch for requests from the local terminal process."""


class TuiActions:
    def __init__(self, controller, router):
        self.controller = controller
        self.router = router

    def handle(self, method, params):
        if method == 'command':
            # The router owns asynchronous MCP and snapshot jobs and reports their results.
            self.router.submit(params['line'])
        elif method == 'interrupt':
            self.controller.interrupt_tui_batches()
        elif method == 'manage':
            return self.controller.manage_policy(params['action'], params.get('policies'), token=params.get('token'))
        elif method == 'operation':
            return self.controller.get_operation(params['identity'])
        elif method == 'set_monitor':
            return self.controller.policy_monitors.set_enabled(params['name'], params['desired'])
        elif method == 'close_monitors':
            self.controller.policy_monitors.close(wait=False)
        elif method == 'emit':
            self.controller._emit(params['message'], params['level'])
        else:
            raise ValueError(f'未知 TUI 请求：{method}')
