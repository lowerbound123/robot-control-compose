import threading
import time

import numpy as np
import pytest
from connector_control_helpers import delayed_robot, receipt
from controller_helpers import call, ready, until

from robot_control.direct_commands import parse_commands


@pytest.mark.parametrize("line", ["reset", "policy first config save", "exit"])
def test_all_mcp_writes_are_readonly_until_take(setup_controller, line):
    controller, _, _ = setup_controller
    ready(controller)
    with pytest.raises(PermissionError):
        controller.submit(line, origin="mcp")
    assert not controller._stop.is_set()


def test_return_waits_for_old_request_and_repeated_return_shares_receipt(setup_controller):
    controller, _, _ = setup_controller
    worker = ready(controller)
    controller.submit("resume")
    until(lambda: len(worker.requests) == 1)
    call(controller, "take")
    first = controller.submit_control("return")
    until(lambda: controller.status()["returning"])
    second = controller.submit_control("return")
    assert second == first
    assert controller.get_operation(first)["status"] not in ("succeeded", "failed")
    with pytest.raises(PermissionError):
        controller.submit("reset", origin="mcp")
    worker.finish(np.zeros((2, 14)))
    assert controller.wait_operation(first, 2)["status"] == "succeeded"
    assert controller.status()["consumed"] == 0


def test_late_error_does_not_interrupt_manual_control(setup_controller):
    controller, _, _ = setup_controller
    worker = ready(controller)
    controller.submit("resume")
    until(lambda: len(worker.requests) == 1)
    call(controller, "take")
    request = worker.requests[-1]
    worker.responses.put({"type": "error", "request_id": request["request_id"], "error": "old inference failed"})
    until(lambda: worker.closed)
    assert controller.status()["control_owner"] == "mcp"
    until(lambda: controller._operation is None)
    move = controller.submit_direct(parse_commands("left:open:-3.4"))
    assert controller.wait_operation(move, 2)["status"] == "succeeded"


def test_return_reset_failure_is_readonly_and_paused(setup_controller):
    controller, _, _ = setup_controller
    worker = ready(controller)
    call(controller, "take")
    def fail(**kwargs):
        raise RuntimeError("reset rejected")
    worker.reset_context = fail
    assert call(controller, "return")["status"] == "failed"
    until(lambda: controller._operation is None)
    assert controller.status()["state"] == "paused"
    assert controller.status()["control_owner"] == "policy"


def test_direct_batch_relative_accumulation_and_clear_queue(setup_controller):
    controller, robot, _ = setup_controller
    ready(controller)
    call(controller, "take")
    steps = parse_commands(["left:up:0.01@fast", "left:up:0.01@fast"])
    op = controller.submit_direct(steps)
    assert controller.wait_operation(op, 2)["status"] == "succeeded"
    assert robot.read_state()["eef"][2] == pytest.approx(.02)
    first = controller.submit_direct(parse_commands(["left:up:0.02@slow", "left:up:1@slow"]))
    until(lambda: controller.direct.active is not None)
    second = controller.submit_direct(parse_commands("right:open"), clear_queue=True)
    result = controller.wait_operation(first, 3)
    assert result["status"] == "cancelled"
    assert result["result"]["completed_steps"] == 1
    assert result["result"]["cancelled_steps"] == 1
    assert controller.wait_operation(second, 2)["status"] == "succeeded"


def test_wait_timeout_does_not_cancel_and_old_samples_never_complete(setup_controller):
    controller, robot, _ = setup_controller
    worker = ready(controller)
    call(controller, "take")
    controller.direct.config["step_timeout_s"] = .2
    robot.feedback_since = lambda arm, seq: []
    op = controller.submit_direct(parse_commands("left:close"))
    assert controller.wait_operation(op, 0)["status"] in ("queued", "running")
    assert controller.wait_operation(op, 2)["status"] == "failed"
    assert controller.status()["state"] == "fault"
    until(lambda: controller._operation is None)
    assert not worker.closed, "manual failure must retain the paused policy model"


def test_pause_cancels_deferred_return_receipt_and_allows_take_again(setup_controller):
    controller, _, _ = setup_controller
    worker = ready(controller)
    controller.submit("resume")
    until(lambda: len(worker.requests) == 1)
    call(controller, "take")
    returning = controller.submit_control("return")
    until(lambda: controller._operation is not None and controller._operation["kind"] == "reset_context")
    pause = controller.submit("pause")
    assert controller.wait_operation(pause, 2)["status"] == "succeeded"
    assert controller.wait_operation(returning, .1)["status"] == "cancelled"
    assert not controller.status()["returning"]
    assert call(controller, "take")["status"] == "succeeded"
    worker.finish(np.zeros((1, 14)))


def test_partial_publish_failure_does_not_consume_and_is_not_retried(setup_controller):
    controller, robot, _ = setup_controller
    worker = ready(controller)
    controller.submit("resume")
    until(lambda: len(worker.requests) == 1)
    count = []
    def broken(values):
        count.append(values)
        raise RuntimeError("right publish failed; already published arms=['left']")
    robot.execute = broken
    worker.finish(np.ones((2, 14)))
    until(lambda: controller.status()["state"] == "fault")
    assert controller.status()["consumed"] == 0
    time.sleep(.03)
    assert len(count) == 1


@pytest.mark.parametrize("line", ["pause extra", "pose restore nonexistent"])
def test_rejected_command_does_not_cancel_accepted_motion(setup_controller, line):
    controller, _, _ = setup_controller
    ready(controller)
    call(controller, "take")
    move = controller.submit_direct(parse_commands("left:up:0.02@slow"))
    until(lambda: controller.direct.active is not None)
    if line == "pause extra":
        with pytest.raises(ValueError):
            call(controller, line)
    else:
        assert call(controller, line)["status"] == "failed"
    assert controller.wait_operation(move, 2)["status"] == "succeeded"


def test_pause_cancels_direct_requests_not_yet_dispatched(setup_controller):
    controller, _, _ = setup_controller
    ready(controller)
    call(controller, "take")
    with controller._lock:
        motion = controller.submit_direct(parse_commands("left:up:0.02@slow"))
        pause = controller.submit("pause")
    assert controller.wait_operation(pause, 2)["status"] == "succeeded"
    assert controller.wait_operation(motion, 2)["status"] == "cancelled"


def test_pause_cancels_older_queued_motion_before_success(setup_controller):
    controller, _, _ = setup_controller
    worker = ready(controller)
    assert controller.wait_operation(controller.submit("pose save home"), 2)["status"] == "succeeded"
    with controller._lock:
        older = [controller.submit(line) for line in
                 ("resume", "reset", "pose restore home", "policy switch second --reset")]
        pause = controller.submit("pause")
    assert controller.wait_operation(pause, 2)["status"] == "succeeded"
    for identity in older:
        result = controller.get_operation(identity)
        assert result["status"] == "cancelled" and "pause" in result["error"]
    assert controller.status()["state"] == "paused"
    assert controller._worker is worker and not worker.closed and not worker.resets


def test_pause_keeps_newer_resume_and_non_motion_requests_in_order(setup_controller):
    controller, _, _ = setup_controller
    worker = ready(controller)
    with controller._lock:
        query = controller.submit("connector list")
        switch = controller.submit("policy switch second")
        pause = controller.submit("pause")
        resume = controller.submit("resume")
    for identity in (pause, query, switch, resume):
        result = controller.wait_operation(identity, 2)
        assert result["status"] == "succeeded", result
    assert worker.closed and controller.status()["policy"] == "second"
    assert controller.status()["state"] == "running"


def test_pause_keeps_later_switch_with_explicit_reset(setup_controller):
    controller, robot, _ = setup_controller
    robot.config["reset_qpos"] = [.125] * 14
    ready(controller)
    with controller._lock:
        old = controller.submit("policy switch second --reset")
        pause = controller.submit("pause")
        new = controller.submit("policy switch second --reset")
    assert controller.wait_operation(pause, 2)["status"] == "succeeded"
    assert controller.get_operation(old)["status"] == "cancelled"
    assert controller.wait_operation(new, 2)["status"] == "succeeded"
    assert controller.status()["policy"] == "second" and controller.status()["hold_name"] == "reset"
    np.testing.assert_array_equal(robot.commands[-1], [.125] * 14)


def test_pause_separates_manual_requests_without_bypassing_client_guard(setup_controller):
    controller, robot, _ = setup_controller
    ready(controller)
    assert call(controller, "take")["status"] == "succeeded"
    status = controller.status()
    guard = {key: status[key] for key in ("run_id", "control_epoch", "generation")}
    with controller._lock:
        old = controller.submit("reset", origin="mcp")
        guarded = controller.submit("reset", origin="mcp", expected_control=guard)
        pause = controller.submit("pause")
        stale = controller.submit_direct(parse_commands("left:up:0.02@fast"), expected_control=guard)
        new = controller.submit_direct(parse_commands("left:up:0.01@fast"))
    assert controller.wait_operation(pause, 2)["status"] == "succeeded"
    assert controller.get_operation(old)["status"] == controller.get_operation(guarded)["status"] == "cancelled"
    result = controller.wait_operation(stale, 2)
    assert result["status"] == "failed" and "control state changed" in result["error"]
    assert controller.wait_operation(new, 2)["status"] == "succeeded"
    assert robot.read_state()["eef"][2] == pytest.approx(.01)
    assert controller.control_owner == "mcp"


def test_rejected_pause_does_not_cancel_older_motion(setup_controller):
    controller, _, _ = setup_controller
    ready(controller)
    assert call(controller, "take")["status"] == "succeeded"
    status = controller.status()
    guard = {key: status[key] for key in ("run_id", "control_epoch", "generation")}
    with controller._lock:
        motion = controller.submit("reset", origin="mcp")
        pause = controller.submit("pause", origin="mcp", expected_control=guard)
        controller.buffer.invalidate()
    assert controller.wait_operation(pause, 2)["status"] == "failed"
    assert controller.wait_operation(motion, 2)["status"] == "succeeded"


def test_queued_take_does_not_let_motion_overtake_pause(setup_controller):
    controller, _, _ = setup_controller
    ready(controller)
    with controller._lock:
        take = controller.submit_control("take")
        motion = controller.submit("reset")
        pause = controller.submit("pause")
    taken = controller.wait_operation(take, 2)
    paused = controller.wait_operation(pause, 2)
    assert taken["status"] == paused["status"] == "succeeded"
    assert paused["completion_control"]["generation"] == taken["completion_control"]["generation"] + 1
    assert controller.get_operation(motion)["status"] == "cancelled"
    assert controller.control_owner == "mcp"


def test_mcp_pause_fences_older_batch_motion_and_keeps_batch_fifo(setup_controller):
    controller, _, _ = setup_controller
    ready(controller)
    assert call(controller, "take")["status"] == "succeeded"
    with controller._lock:
        old = controller.submit_tui_batch("status\nreset\nstatus")
        independent = controller.submit_tui_batch("record auto off\nrecord status")
        pause = controller.submit("pause", origin="mcp")
        new = controller.submit_tui_batch("pause\nreset")
    assert controller.wait_operation(pause, 2)["status"] == "succeeded"
    older = controller.wait_operation(old, 2)
    assert older["status"] == "cancelled"
    assert [row["status"] for row in older["result"]["steps"]] == ["succeeded", "cancelled", "cancelled"]
    assert "started_at" not in older["result"]["steps"][1]
    assert controller.wait_operation(independent, 2)["status"] == "succeeded"
    assert controller.wait_operation(new, 2)["status"] == "succeeded"
    assert controller.control_owner == "mcp"


def test_pause_keeps_submitted_reset_in_connector_fifo_until_ack(setup_controller, monkeypatch):
    controller, robot, _ = setup_controller
    submitted, replies = delayed_robot(monkeypatch, robot)
    worker = ready(controller)
    worker.supports_resume_context = True
    worker.reset_motion_context = worker.reset_context
    reset = controller.submit("reset")
    until(lambda: controller._motion is not None and controller._motion.get("awaiting_publication"))
    with controller._lock:
        target = controller._motion["awaiting_publication"]
        older = controller.submit("resume")
        pause = controller.submit("pause")
    assert controller.wait_operation(pause, 2)["status"] == "succeeded"
    with controller._lock:
        assert controller.get_operation(reset)["status"] == controller.get_operation(older)["status"] == "cancelled"
        assert target in controller._publications
        assert all(row["hold"] for key, row in controller._publications.items() if key > target)
        replies.extend(receipt(identity) for identity, *_ in submitted)
    until(lambda: target not in controller._publications)
    assert controller.status()["state"] == "paused" and not worker.resets


def test_full_command_queue_cannot_block_exit(setup_controller):
    controller, _, _ = setup_controller
    ready(controller)
    with controller._lock:
        for _ in range(controller.operations.max_pending):
            controller.submit("policy first config set params.value 2")
        exit_operation = controller.submit("exit")
    assert controller.done.wait(2)
    assert controller.get_operation(exit_operation)["status"] == "succeeded"


def test_local_reset_waits_for_return_lifecycle_and_remains_paused(setup_controller):
    controller, _, _ = setup_controller
    worker = ready(controller)
    controller.submit("resume")
    until(lambda: len(worker.requests) == 1)
    call(controller, "take")
    returning = controller.submit_control("return")
    until(lambda: controller._operation is not None)
    resetting = controller.submit("reset")
    assert controller.wait_operation(resetting, .05)["status"] == "queued"
    worker.finish(np.zeros((1, 14)))
    assert controller.wait_operation(returning, 2)["status"] == "succeeded"
    assert controller.wait_operation(resetting, 2)["status"] == "succeeded"
    assert controller.status()["state"] == "paused"


def test_return_feedback_failure_finishes_receipt_and_can_recover(setup_controller):
    controller, robot, _ = setup_controller
    worker = ready(controller)
    call(controller, "take")
    lost = {"feedback": False}
    read_state, reset_context = robot.read_state, worker.reset_context
    def read():
        if lost["feedback"]:
            raise RuntimeError("stale feedback after reset_context")
        return read_state()
    def reset(**kwargs):
        reset_context(**kwargs)
        lost["feedback"] = True
    robot.read_state, worker.reset_context = read, reset
    operation = controller.submit_control("return")
    result = controller.wait_operation(operation, .3)
    assert result["status"] == "failed", result
    assert controller.status()["state"] == "paused"
    assert controller.status()["control_owner"] == "policy"
    assert not controller.status()["returning"] and not worker.closed
    lost["feedback"] = False
    worker.reset_context = reset_context
    assert call(controller, "take")["status"] == "succeeded"
    assert call(controller, "return")["status"] == "succeeded"


def test_queued_take_cannot_undo_return_readonly_gate(setup_controller):
    controller, _, _ = setup_controller
    ready(controller)
    with controller._lock:
        take = controller.submit_control("take")
        for _ in range(20):
            controller.submit_control("take")
        returning = controller.submit_control("return")
    assert controller.wait_operation(take, 1)["status"] == "succeeded"
    with pytest.raises(PermissionError):
        controller.submit_direct(parse_commands("left:up:0.01@fast"))
    assert controller.wait_operation(returning, 2)["status"] == "succeeded"


def test_pending_return_stops_advancing_active_manual_trajectory(setup_controller):
    controller, robot, _ = setup_controller
    ready(controller)
    call(controller, "take")
    motion = controller.submit_direct(parse_commands("left:up:1@slow"))
    until(lambda: controller.direct.active is not None)
    with controller._lock:
        before = robot.read_state()["eef"][2]
        for _ in range(20):
            controller.submit_control("take")
        returning = controller.submit_control("return")
    assert controller.wait_operation(returning, 2)["status"] == "succeeded"
    assert controller.get_operation(motion)["status"] == "cancelled"
    assert robot.read_state()["eef"][2] == pytest.approx(before, abs=1e-9, rel=0)


def test_mixed_policy_publishes_modes_on_control_thread(setup_controller):
    controller, robot, _ = setup_controller
    worker = ready(controller)
    record = controller.registry.get("first")
    record.config["execution"].update(control_mode="mixed", call_every_actions=10)
    threads = []
    original = robot.execute_arms
    def record_publish(targets):
        threads.append(threading.current_thread().name)
        original(targets)
    robot.execute_arms = record_publish
    controller.submit("resume")
    until(lambda: len(worker.requests) == 1)
    request = worker.requests[-1]
    assert request["action_chunk"] == {"actions": [], "modes": []}
    worker.responses.put({"type": "result", "images_released": True, **{key: request[key] for key in ("request_id", "generation", "config_version")},
                          "actions": [[0] * 14, [.1] * 14, [.2] * 14], "modes": ["qpos", "epos", "qpos"]})
    until(lambda: controller.status()["consumed"] == 3)
    assert any(mode == {"left": "epos", "right": "epos"} for mode in robot.command_modes)
    assert set(threads) == {"rc-control"}
