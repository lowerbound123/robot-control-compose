import threading
import time

import numpy as np
import pytest

from config_helpers import read_config
from controller_helpers import FakeProcess, ready, until


def test_sync_wait_repeats_hold_and_exit_remains_responsive(setup_controller):
    controller, robot, _ = setup_controller
    process = ready(controller)
    controller.submit("resume")
    until(lambda: len(process.requests) == 1)
    count = len(robot.commands)
    held = controller._hold.copy()
    time.sleep(0.08)
    assert len(robot.commands) > count
    np.testing.assert_allclose(robot.commands[count:], [held]*(len(robot.commands)-count))
    assert controller.buffer.consumed == 0 and len(process.requests) == 1
    controller.submit("exit")
    assert controller.done.wait(2)
    assert process.closed and controller.exit_code == 0, controller.read_events()


def test_monitor_close_failure_still_finishes_exit_receipt_and_stops_manager(setup_controller, monkeypatch):
    controller, _, _ = setup_controller
    ready(controller)
    close = controller.policy_monitors.close

    def fail_after_close(**kwargs):
        close(**kwargs)
        raise OSError("monitor close failed")

    monkeypatch.setattr(controller.policy_monitors, 'close', fail_after_close)
    receipt = controller.submit("exit")
    assert controller.done.wait(3)
    assert not controller._manager.is_alive()
    assert controller.exit_code != 0
    assert controller.get_operation(receipt)['status'] == 'failed'


def test_async_single_request_and_consumption_progress(setup_controller):
    controller, robot, _ = setup_controller
    process = ready(controller)
    controller.submit('policy first config set execution.mode "async"')
    until(lambda: controller.status()["config_version"] == 2)
    controller.submit("resume")
    until(lambda: len(process.requests) == 1)
    process.finish(np.ones((12,14)))
    until(lambda: len(process.requests) == 2)
    until(lambda: controller.status()["consumed"] >= 12)
    assert len(process.requests) == 2
    assert controller.status()["queue_remaining"] == 0


def test_stale_result_after_pause_is_discarded_and_resume_resets(setup_controller):
    controller, robot, _ = setup_controller
    process = ready(controller)
    controller.submit("resume")
    until(lambda: len(process.requests) == 1)
    controller.submit("pause")
    until(lambda: controller.status()["state"] == "paused")
    process.finish(np.ones((5,14)))
    until(lambda: not controller.status()["in_flight"])
    assert controller.status()["queue_remaining"] == 0
    controller.submit("resume")
    until(lambda: len(process.requests) == 2)
    assert process.resets >= 2


def test_config_callback_reset_and_plain_patch_preserve_worker(setup_controller):
    controller, robot, _ = setup_controller
    process = ready(controller)
    controller.submit("policy first config set params.value 9")
    until(lambda: controller.status()["config_version"] == 2)
    assert FakeProcess.instances[-1] is process and not process.closed
    controller.submit("policy first config set execution.call_every_actions 3")
    until(lambda: controller.status()["config_version"] == 3)
    assert FakeProcess.instances == [process] and not process.closed
    assert process.resets == 1
    assert process.config["execution"]["call_every_actions"] == 3


def test_state_save_load_and_fifo_resume_then_load(setup_controller):
    controller, robot, directory = setup_controller
    ready(controller)
    expected = robot.read_state()["qpos"]
    controller.submit("pose save pose")
    path = directory / "outputs" / "state_saves" / "pose.json"
    until(path.exists)
    controller.submit("resume")
    operation = controller.submit("pose restore pose")
    until(lambda: controller.get_operation(operation)["status"] == "succeeded")
    assert controller.status().get("hold_name") == "pose"
    assert controller.status()["state"] == "paused"
    assert read_config(path)["qpos"] == expected


def test_rc_cold_parameter_changes_draft_without_changing_active(setup_controller):
    controller, robot, _ = setup_controller
    ready(controller)
    receipt = controller.submit("config rc set frequency_hz 5")
    assert controller.wait_operation(receipt, 3)["status"] == "succeeded"
    assert controller.query("config rc show")["draft"]["frequency_hz"] == 5
    assert controller.config["frequency_hz"] == 100


def test_exit_cancels_initialize_and_repeated_exit_is_idempotent(setup_controller):
    controller, robot, _ = setup_controller
    FakeProcess.hang_start = True
    controller.start()
    until(lambda: FakeProcess.instances and FakeProcess.instances[-1].alive)
    controller.submit("exit")
    controller.submit("exit")
    assert controller.done.wait(2)
    assert all(item.closed for item in FakeProcess.instances)
    assert FakeProcess.order.count(("close", "first")) == 1


def test_exit_during_reset_stops_movement_and_closes(setup_controller):
    controller, robot, _ = setup_controller
    ready(controller)
    controller.submit("reset")
    controller.submit("exit")
    assert controller.done.wait(2)
    assert robot.closed


def test_pause_wins_over_already_queued_resume_ack(setup_controller):
    controller, robot, _ = setup_controller
    process = ready(controller)
    entered, finish = threading.Event(), threading.Event()
    def reset(cancel_event=None):
        entered.set()
        assert finish.wait(2)
    process.reset_context = reset
    controller.submit("resume")
    assert entered.wait(2)
    with controller._lock:
        finish.set()
        until(lambda: not controller._results.empty())
        controller.submit("pause")
    until(lambda: controller.status()["state"] == "paused")
    time.sleep(0.05)
    assert controller.status()["state"] == "paused"
    assert process.requests == []


def test_failed_close_does_not_recycle_reader_lease(setup_controller):
    controller, robot, _ = setup_controller
    process = ready(controller)
    pool = controller._pool
    for camera in ("head", "left_wrist", "right_wrist"):
        pool.publish(camera, np.zeros((2, 2, 3), np.uint8), 1.0)
    lease = pool.acquire()
    with controller._lock:
        controller._inflight = {"worker": process, "lease": lease}
        close = process.close
        process.alive = False
        def fail(*, deadline=None):
            raise RuntimeError("descendant remains")
        process.close = fail
        try:
            with pytest.raises(RuntimeError):
                controller._close_worker(process)
            controller._clear_finished_lease()
            # A closed pool cannot reclaim a segment while an unconfirmed reader lease is held.
            pool.close()
            assert pool._bytes > 0
        finally:
            process.close = close
        controller._close_worker(process)
        controller._clear_finished_lease()
        assert controller._inflight is None
        assert pool._bytes == 0


def test_delayed_command_cannot_burst_slew_steps(setup_controller):
    controller, robot, _ = setup_controller
    ready(controller)
    times = []
    execute, command = robot.execute, controller._command
    def record(action):
        times.append(time.monotonic())
        execute(action)
    def delayed(line):
        if line == "pose save slow":
            time.sleep(0.035)
        command(line)
    robot.execute = record
    controller._command = delayed
    controller.submit("pose save slow")
    until(lambda: len(times) >= 8)
    assert min(np.diff(times)) >= 0.008


def test_stale_feedback_stops_reset_and_holds_last_command(setup_controller):
    controller, robot, _ = setup_controller
    ready(controller)
    old = robot.read_state()["qpos"]
    def stale():
        raise RuntimeError("stale arm feedback")
    robot.read_state = stale
    before = len(robot.commands)
    controller.submit("reset")
    until(lambda: controller.status()["state"] == "fault")
    time.sleep(0.025)
    assert all(np.array_equal(action, old) for action in robot.commands[before:])


def test_log_write_failure_does_not_prevent_exit(setup_controller):
    controller, robot, _ = setup_controller
    ready(controller)
    controller._recorder._process.kill()
    controller.submit("status")
    until(lambda: controller.exit_code == 1)
    controller.submit("exit")
    assert controller.done.wait(2)
    assert controller.exit_code == 1 and robot.closed


def test_failed_publish_keeps_last_successful_target(setup_controller):
    controller, robot, _ = setup_controller
    ready(controller)
    before = np.asarray(robot.read_state()["qpos"])
    execute = robot.execute
    def fail_new(action):
        if not np.array_equal(action, before):
            raise RuntimeError("publish failed")
        execute(action)
    robot.execute = fail_new
    controller.submit("reset")
    until(lambda: controller.status()["state"] == "fault")
    np.testing.assert_array_equal(controller._hold, before)
    np.testing.assert_array_equal(controller.limiter.previous, before)


def test_start_log_failure_cleans_without_waiting_for_unstarted_loop(setup_controller, monkeypatch):
    controller, robot, _ = setup_controller
    controller.outputs.mkdir(parents=True)
    (controller.outputs / 'logs').write_text('blocks log directory creation')
    images = controller._pool
    with pytest.raises((OSError, RuntimeError)):
        controller.start()
    assert controller.done.is_set() and controller.exit_code == 1
    assert robot.closed and images._closed and images._bytes == 0
