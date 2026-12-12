import threading

import numpy as np
import pytest

from connector_control_helpers import delayed_robot, receipt
from controller_helpers import call, ready, report, until
from robot_control.direct_commands import parse_commands


def rejection(identity):
    return dict(
        receipt(identity, False),
        error="unreachable right wrist",
        arms={"left": "not_published", "right": "not_published"},
        rejection={"code": "unreachable", "arm": "right"},
    )


def next_submission(rc):
    previous = rc._last_submission
    until(lambda: rc._last_submission != previous)
    return rc._last_submission


def reply_through(rc, replies, last, overrides):
    """Deliver the whole FIFO prefix together, including any intermediate holds."""
    with rc._lock:
        assert last in rc._publications
        for identity in rc._publications:
            replies.append(overrides.get(identity, receipt(identity)))
            if identity == last:
                break
        rc._wake.set()


@pytest.mark.parametrize("command", ["reset", "policy switch second --reset"])
@pytest.mark.parametrize("reject_motion", [False, True])
def test_reset_settles_only_its_own_rejection(setup_controller, monkeypatch, command, reject_motion):
    rc, robot, _ = setup_controller
    _, replies = delayed_robot(monkeypatch, robot)
    robot.target_rejection_v1 = True
    ready(rc)
    old = next_submission(rc)
    operation = rc.submit(command)
    until(lambda: (rc._motion or {}).get("awaiting_publication"))
    with rc._lock:
        target = rc._motion["awaiting_publication"]
        old_generation = rc._publications[old]["generation"]
        assert old_generation < rc._publications[target]["generation"]
        rejected = target if reject_motion else old
        reply_through(rc, replies, target, {rejected: rejection(rejected)})
    result = rc.wait_operation(operation, 2)
    assert result["status"] == ("failed" if reject_motion else "succeeded"), result
    status = rc.connector_status()
    assert status["connected"] and rc._operation is None and rc._motion is None
    detail = status["last_rejection"]
    assert detail["request_id"] == rejected
    if reject_motion:
        assert detail["operation_id"] == operation
        assert result["error"] == "unreachable right wrist"
    else:
        assert not status["rejection_draining"] and detail["buffer_generation"] == old_generation
        assert rc.status()["policy"] == ("first" if command == "reset" else "second")


def test_old_hold_and_completed_direct_cannot_fail_next_direct(setup_controller, monkeypatch):
    rc, robot, _ = setup_controller
    _, replies = delayed_robot(monkeypatch, robot)
    robot.target_rejection_v1 = True
    # Two-arm requests keep the mock at its measured pose. There is always
    # another publication between the first ACK and arrival confirmation.
    published = {}
    poll = robot.poll_results

    def poll_direct():
        rows = poll()
        published.update((row["id"], row) for row in rows)
        return rows

    def execute_arms(targets):
        robot.last_submission = robot.execute(targets["left"]["values"] + targets["right"]["values"])
        return robot.last_submission

    monkeypatch.setattr(robot, "execute_arms", execute_arms)
    robot.poll_results = poll_direct
    robot.publication = published.get
    ready(rc)
    assert call(rc, "take")["status"] == "succeeded"
    generation = rc.buffer.generation
    stale = next_submission(rc)
    for attempt in range(3):
        operation = rc.submit_direct(parse_commands("both:open:-5"))
        until(lambda: rc.status()["direct"]["active_operation"] == operation)
        with rc._lock:
            target = rc.direct.active["publication_requests"]["right"]
            rejected = target if attempt == 2 else stale
            reply_through(rc, replies, target, {rejected: rejection(rejected)})
        result = rc.wait_operation(operation, 2)
        if attempt == 2:
            assert result["status"] == "failed" and result["result"]["failed_steps"] == 1
            assert rc.connector_status()["last_rejection"]["operation_id"] == operation
        else:
            assert result["status"] == "succeeded", result
            assert rc.buffer.generation == generation and rc.control_owner == "mcp"
            with rc._lock:
                stale = next(i for i, p in rc._publications.items() if not p["hold"])


def test_old_rejections_do_not_cancel_policy_handoff_or_episode(setup_controller, monkeypatch):
    rc, robot, _ = setup_controller
    _, replies = delayed_robot(monkeypatch, robot)
    robot.target_rejection_v1 = True
    worker = ready(rc)
    entered, release = threading.Event(), threading.Event()

    def resume_context(cancel_event):
        entered.set()
        assert release.wait(2)
        assert not cancel_event.is_set()

    monkeypatch.setattr(worker, "reset_context", resume_context)
    assert call(rc, "take")["status"] == "succeeded"
    manual_hold = next_submission(rc)
    episode = rc.submit_policy_wait()
    try:
        assert entered.wait(1)
        context_hold = next_submission(rc)
        reply_through(rc, replies, manual_hold, {manual_hold: rejection(manual_hold)})
        until(lambda: manual_hold not in rc._publications)
        with rc._lock:
            assert not rc._operation["cancel"].is_set()
            assert rc.get_policy_result(episode)["status"] == "running"
    finally:
        release.set()
    until(lambda: worker.requests)
    reply_through(rc, replies, context_hold, {context_hold: rejection(context_hold)})
    until(lambda: context_hold not in rc._publications)
    assert rc.get_policy_result(episode)["status"] == "running"
    report(worker)
    assert rc.wait_operation(episode, 2)["status"] == "succeeded"
    assert rc.control_owner == "mcp"


def test_current_slew_rejection_fails_reset_before_final_target(setup_controller, monkeypatch):
    rc, robot, _ = setup_controller
    _, replies = delayed_robot(monkeypatch, robot)
    robot.target_rejection_v1 = True
    robot.config["safety"] = {"enabled": True, "max_delta_per_step": [.01] * 14}
    ready(rc)
    operation = rc.submit("reset")
    until(lambda: any(not p["hold"] for p in rc._publications.copy().values()))
    with rc._lock:
        first = next(i for i, p in rc._publications.items() if not p["hold"])
        assert "awaiting_publication" not in rc._motion
        reply_through(rc, replies, rc._last_submission, {first: rejection(first)})
    result = rc.wait_operation(operation, 2)
    assert result["status"] == "failed" and result["error"] == "unreachable right wrist"
    assert rc.connector_status()["last_rejection"]["operation_id"] == operation


def test_episode_rejection_keeps_first_cause_and_drains_later_hold_watermark(setup_controller, monkeypatch):
    rc, robot, _ = setup_controller
    submitted, replies = delayed_robot(monkeypatch, robot)
    robot.target_rejection_v1 = True
    worker = ready(rc)
    assert call(rc, "take")["status"] == "succeeded"
    episode = rc.submit_policy_wait()
    until(lambda: worker.requests)
    worker.finish([[.4] * 14])
    until(lambda: any("buffer_token" in p for p in rc._publications.copy().values()))
    hold = next_submission(rc)
    with rc._lock:
        target = next(i for i, p in rc._publications.items() if "buffer_token" in p)
        assert rc._publications[hold]["hold"]
        state = robot.read_state()
        monkeypatch.setattr(robot, "read_state", lambda: state)
        watermark = state["sequences"]["right"] + 1
        later = dict(rejection(hold), error="late hold", feedback_watermarks={"right": watermark})
        count = len(submitted)
        reply_through(rc, replies, rc._last_submission, {target: rejection(target), hold: later})
    result = rc.wait_operation(episode, 2)
    assert result["status"] == "failed" and result["reason"] == "unreachable right wrist"
    with rc._lock:
        detail = rc.connector_status()["last_rejection"]
        assert detail["operation_id"] == episode and detail["request_id"] == target and not detail["stale"]
        assert rc._rejection_drain["boundary"]["right"] == watermark
        assert rc.control_owner == "mcp" and rc.buffer.consumed == 0 and len(submitted) == count
        state["sequences"] = {"left": watermark + 1, "right": watermark + 1}
    until(lambda: len(submitted) > count)
    np.testing.assert_allclose(submitted[count][1], state["qpos"])
    assert rc._worker is worker and rc.status()["state"] == "paused"


def test_stale_partial_publication_still_blocks_new_motion_in_same_batch(setup_controller, monkeypatch):
    rc, robot, _ = setup_controller
    _, replies = delayed_robot(monkeypatch, robot)
    robot.target_rejection_v1 = True
    robot.config["reconnect_attempts"] = 0
    ready(rc)
    rejected = next_submission(rc)
    partial = next_submission(rc)
    operation = rc.submit("reset")
    until(lambda: (rc._motion or {}).get("awaiting_publication"))
    reply_through(rc, replies, rc._motion["awaiting_publication"],
                  {rejected: rejection(rejected), partial: receipt(partial, False)})
    until(lambda: rc.connector_status()["retry_available"])
    assert rc.status()["state"] == "connector_fault" and not rc.connector_status()["rejection_draining"]
    assert rc.get_operation(operation)["status"] == "cancelled"


def test_rejected_target_drains_success_without_restarting_or_consuming(setup_controller, monkeypatch):
    rc, robot, _ = setup_controller
    submitted, replies = delayed_robot(monkeypatch, robot)
    robot.target_rejection_v1 = True
    worker = ready(rc)
    rc.registry.get("first").config["execution"].update(mode="async", call_every_actions=100)
    rc.submit("resume")
    until(lambda: worker.requests)
    worker.finish(np.ones((10, 14)))
    until(lambda: sum(row[1][6] >= 0 for row in submitted) >= 2)
    with rc._lock:
        first = next(i for i, v, _ in submitted if v[6] >= 0)
        count = len(submitted)
        replies.extend(rejection(i) if i == first else receipt(i) for i, *_ in submitted if i <= first)
    until(lambda: rc.status()["state"] == "paused")
    with rc._lock:
        assert rc._connected and len(submitted) == count and rc._hold is None
        replies.extend(receipt(i) for i, *_ in submitted if i > first)
    until(lambda: len(submitted) > count)
    assert rc.buffer.consumed == 0 and rc._worker is worker
    assert rc.connector_status()["last_rejection"]["arm"] == "right"
    assert rc.status()["state"] == "paused" and not robot.closed
    np.testing.assert_allclose(submitted[count][1], robot.read_state()["qpos"])


def test_rejection_requires_explicit_evidence():
    from rc_connector_sdk.actions import valid_rejection

    targets = {"left": {}, "right": {}}
    assert valid_rejection(rejection(2), targets)
    for change in [
        dict(events=[{"arm": "left"}]),
        dict(arms={"right": "not_published"}),
        dict(success=True),
        dict(rejection={"code": "timeout", "arm": "right"}),
        dict(arms={"left": "unknown", "right": "not_published"}),
    ]:
        assert not valid_rejection(dict(rejection(2), **change), targets)


@pytest.mark.parametrize("failure_first", [True, False])
def test_incomplete_publication_wins_over_rejection(setup_controller, monkeypatch, failure_first):
    rc, robot, _ = setup_controller
    robot.config["reconnect_attempts"] = 0
    robot.target_rejection_v1 = True
    submitted, replies = delayed_robot(monkeypatch, robot)
    ready(rc)
    until(lambda: len(submitted) >= 2)
    with rc._lock:
        first, second = submitted[:2]
        replies.extend(
            [receipt(first[0], False), rejection(second[0])]
            if failure_first
            else [rejection(first[0]), receipt(second[0], False)]
        )
        replies.extend(receipt(i) for i, *_ in submitted[2:])
    until(lambda: rc.connector_status()["retry_available"])
    assert rc.status()["state"] == "connector_fault"
    assert not rc.connector_status()["rejection_draining"]
