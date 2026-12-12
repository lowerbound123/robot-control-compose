import asyncio
import time

import pytest
from command_helpers import SOURCE, command_controller as command_controller, completed
from controller_helpers import until


def test_local_commands_during_inference_preserve_generation_and_consume(command_controller):
    controller, _ = command_controller
    controller.submit("resume")
    until(lambda: controller.status()["in_flight"])
    generation = controller.status()["generation"]
    first = controller.submit('policy first meet "first value"')
    second = controller.submit("policy first meet second")
    assert completed(controller, first)["result"] == "first value"
    assert completed(controller, second)["result"] == "second"
    assert controller.status()["generation"] == generation
    until(lambda: controller.status()["consumed"] >= 1)
    controller.submit("pause")


def test_help_and_error_isolation(command_controller):
    controller, _ = command_controller
    assert "meet <str>" in controller.local_help()
    help_id = controller.submit("policy help first delay")
    assert "0.15" in completed(controller, help_id)["result"]["help"]
    bad = controller.submit("policy first bad")
    ok = controller.submit('policy first unlimited "with spaces" .02')
    assert completed(controller, bad)["status"] == "failed"
    assert completed(controller, ok)["result"] == "with spaces"
    assert controller.status()["state"] == "paused"
    invalid = controller.submit("policy first delay label not-a-float")
    assert completed(controller, invalid)["status"] == "failed"
    assert controller._worker.alive


def test_timeout_unloads_worker_cancels_peers_and_requires_switch(command_controller):
    controller, _ = command_controller
    worker = controller._worker
    slow = controller.submit("policy first delay slow .8")
    peer = controller.submit("policy first unlimited peer 1")
    assert completed(controller, slow)["status"] == "failed"
    assert "timeout" in controller.get_operation(slow)["error"]
    assert completed(controller, peer)["status"] == "cancelled"
    until(lambda: controller._worker is None, 8)
    assert not worker.alive
    assert controller.status()["state"] == "paused"
    assert not controller._local_specs()
    assert completed(controller, controller.submit("resume"))["status"] == "failed"


def test_queued_command_cannot_run_on_replacement_worker(command_controller):
    controller, root = command_controller
    with controller._lock:
        switch = controller.submit("policy switch second")
        old = controller.submit("policy first unlimited stale .01")
    assert completed(controller, switch)["status"] == "succeeded"
    assert completed(controller, old)["status"] == "cancelled"
    assert not (root / "policy" / "second" / "stale.start").exists()


def test_pause_and_take_do_not_cancel_active_command(command_controller):
    controller, root = command_controller
    task = controller.submit("policy first unlimited active .25")
    until(lambda: (root / "policy" / "first" / "active.start").exists())
    controller.submit("pause")
    take = controller.submit_control("take")
    assert completed(controller, take)["status"] == "succeeded"
    assert completed(controller, task)["status"] == "succeeded"
    assert controller.status()["control_owner"] == "mcp"


def test_mcp_custom_commands_require_take_and_support_targeted_help(command_controller):
    from robot_control.mcp_server import MCPService
    from mcp_helpers import client
    controller, root = command_controller
    service = MCPService(controller, {"port": 0}, allow_ephemeral=True)
    service.start()
    try:
        async def scenario():
            async with client(service.url) as session:
                for takeover in (False, True):
                    if takeover:
                        await session.call_tool("take", {})
                    result = await session.call_tool("command", {"line": "policy first unlimited forbidden .01", "wait": True})
                    assert result.is_error is not takeover
                    help_result = await session.call_tool("help", {})
                    assert "unlimited" not in str(help_result)
                    targeted = await session.call_tool('help', {'policy_id': 'first', 'command': 'unlimited'})
                    assert not targeted.is_error and 'unlimited' in str(targeted.structured_content)
        asyncio.run(scenario())
        assert (root / "policy" / "first" / "forbidden.start").exists()
    finally:
        service.close()


def test_timeout_during_return_cannot_leave_return_receipt_running(command_controller):
    controller, root = command_controller
    completed(controller, controller.submit_control("take"))
    task = controller.submit("policy first delay active .8")
    until(lambda: (root / "policy" / "first" / "active.start").exists())
    returning = controller.submit_control("return")
    assert completed(controller, task)["status"] == "failed"
    assert completed(controller, returning)["status"] in ("failed", "cancelled")
    until(lambda: controller._worker is None, 8)
    assert controller.status()["state"] == "paused"
    assert controller.status()["returning"] is False


def test_timeout_during_mcp_motion_preserves_owner_and_motion(command_controller):
    from robot_control.direct_commands import structured_step
    controller, _ = command_controller
    completed(controller, controller.submit_control("take"))
    # A sufficiently distant target stays active while the model is unloaded.
    motion = controller.submit_direct([structured_step(4, {"left": {"end_pos": [.3, 0, 0, 0, 0, 0]}}, "slow")])
    task = controller.submit("policy first delay slow .4")
    assert completed(controller, task)["status"] == "failed"
    until(lambda: controller._worker is None, 8)
    assert controller.status()["control_owner"] == "mcp"
    assert controller.get_operation(motion)["status"] == "running", str(controller.get_operation(motion))


def test_shutdown_cancels_queued_and_bounds_unlimited_active_commands(command_controller):
    controller, root = command_controller
    calls = [controller.submit(f"policy first unlimited hang{i} 30") for i in range(3)]
    until(lambda: (root / "policy" / "first" / "hang1.start").exists())
    worker = controller._worker
    started = time.monotonic()
    controller.submit("exit")
    assert controller.done.wait(9)
    assert time.monotonic() - started < 9
    assert not worker.alive
    assert not (root / "policy" / "first" / "hang2.start").exists()
    assert all(controller.get_operation(identity)["status"] == "cancelled" for identity in calls)


def test_headless_calls_configured_command(command_controller):
    import io
    from robot_control.cli import run_headless
    controller, _ = command_controller
    output = io.StringIO()
    class Input:
        def __iter__(self):
            yield 'policy first unlimited "local stdin" .01\n'
            until(lambda: any('succeeded: "local stdin"' in event['message'] for event in controller.read_events()['events']))
            yield 'exit\n'
    run_headless(controller, stdin=Input(), stdout=output)
    assert 'succeeded: "local stdin"' in output.getvalue()


def test_worker_crash_settles_call_and_removes_commands(command_controller):
    controller, _ = command_controller
    call = controller.submit("policy first die")
    assert completed(controller, call)["status"] == "failed"
    until(lambda: controller._worker is None, 5)
    assert not controller._local_specs()


@pytest.mark.parametrize("command_controller", [SOURCE.replace('context["barrier"].wait(3)\n    return [[0] * 14]', 'return [[0] * 14]')], indirect=True)
def test_timeout_during_running_policy_stops_consuming(command_controller):
    controller, _ = command_controller
    completed(controller, controller.submit("resume"))
    until(lambda: controller.status()["consumed"] > 2)
    task = controller.submit("policy first delay slow .5")
    assert completed(controller, task)["status"] == "failed"
    until(lambda: controller._worker is None, 8)
    before = controller.status()["consumed"]
    time.sleep(.05)
    assert controller.status()["consumed"] == before
    assert controller.status()["state"] == "paused"


def test_timeout_does_not_reopen_writes_for_queued_return(command_controller, monkeypatch):
    controller, root = command_controller
    completed(controller, controller.submit_control("take"))
    task = controller.submit("policy first delay slow .6")
    until(lambda: (root / "policy" / "first" / "slow.start").exists())
    snapshots = []
    original = controller._poll_policy_commands
    def poll():
        original()
        if controller.get_operation(task)["status"] == "failed" and not snapshots:
            snapshots.append(controller.control_owner != "mcp" or controller._return_requested)
    monkeypatch.setattr(controller, "_poll_policy_commands", poll)
    with controller._lock:
        controller.submit_control("take")
        returning = controller.submit_control("return")
        time.sleep(.2)
    assert completed(controller, returning)["status"] == "failed"
    assert snapshots == [True]
    assert controller.status()["control_owner"] == "policy"
    with pytest.raises(PermissionError):
        controller.submit("reset", origin="mcp")


@pytest.mark.parametrize("line", ["resume", "policy first config set params.value 2"])
def test_pause_of_deferred_lifecycle_reopens_command_gate(command_controller, line):
    controller, _ = command_controller
    completed(controller, controller.submit("resume"))
    until(lambda: controller.status()["in_flight"])
    lifecycle = controller.submit(line)
    until(lambda: controller._operation is not None and not controller._operation["launched"])
    completed(controller, controller.submit("pause"))
    assert completed(controller, lifecycle)["status"] == "cancelled"
    # Both commands must reach the still-running inference's three-party barrier.
    first, second = controller.submit("policy first meet first"), controller.submit("policy first meet second")
    assert completed(controller, first)["result"] == "first"
    assert completed(controller, second)["result"] == "second"
    assert controller.status()["state"] == "paused"


def test_switch_preflight_failure_reopens_old_worker_commands(command_controller, monkeypatch):
    controller, _ = command_controller
    worker = controller._worker
    def invalid(*args): raise ValueError("environment unavailable")
    monkeypatch.setattr(controller.registry, "snapshot", invalid)
    assert completed(controller, controller.submit("policy switch second"))["status"] == "failed"
    call = controller.submit("policy first unlimited recovered .01")
    assert completed(controller, call)["result"] == "recovered"
    assert controller._worker is worker
    assert controller.status()["state"] != "running"


def test_duplicate_json_result_only_fails_that_call(command_controller):
    controller, _ = command_controller
    worker = controller._worker
    call = controller.submit("policy first duplicate")
    assert completed(controller, call)["status"] == "failed"
    following = controller.submit("policy first unlimited healthy .01")
    assert completed(controller, following)["result"] == "healthy"
    assert controller._worker is worker and worker.alive


@pytest.mark.parametrize("name", ["huge_error", "surrogate_error", "broken_error"])
def test_exception_formatting_cannot_strand_a_command(command_controller, name):
    controller, _ = command_controller
    worker = controller._worker
    call = controller.submit(f"policy first {name}")
    result = completed(controller, call, timeout=2)
    assert result["status"] == "failed"
    assert len(result["error"].encode("utf-8")) < 65536
    assert worker.alive
    following = controller.submit("policy first unlimited healthy .01")
    assert completed(controller, following)["result"] == "healthy"


def test_local_direct_name_is_not_cancelled_as_mcp_motion(command_controller):
    controller, _ = command_controller
    with controller._lock:
        call = controller.submit("policy first direct")
        controller.submit("pause")
    assert completed(controller, call)["result"] == "pong"
