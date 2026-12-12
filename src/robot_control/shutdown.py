"""Bounded cleanup. Lifecycle jobs retire resources, the control thread finalizes receipts."""
from contextlib import contextmanager
import time

from .log_format import format_log_time
from .runtime_manager import BlockedCleanup, remaining


def close_worker(rc, worker, deadline=None, *, handles=None):
    if worker is None:
        return
    deadline = deadline if deadline is not None else rc._cleanup_deadline()
    owners = tuple(worker.member_workers().values()) if hasattr(worker, 'member_workers') else (worker,)
    handles = rc._runtime_groups.get(worker, ()) if handles is None else handles
    for owner in owners:
        rc._external.begin_close(owner, deadline=deadline)
    forced = False
    sdk_error = None
    try:
        if rc.runtime:
            # Reserve container/external fallback time inside the same total budget.
            sdk_deadline = min(deadline - min(15, remaining(deadline)/2),
                               time.monotonic() + rc.config.get('timeouts', {}).get('release_s', 30) + 6)
            forced = worker.close(deadline=sdk_deadline)
        else:
            forced = worker.close(deadline=deadline)
    except Exception as exc:
        sdk_error = exc
        forced = True
    if time.monotonic() > deadline:
        forced = True
        sdk_error = sdk_error or TimeoutError('policy cleanup deadline exceeded')
    if forced:
        rc.exit_code = 1
        if rc.runtime:
            rc.runtime.cleanup_forced = True
            for handle in handles:
                handle.cleanup_forced = True
                rc.runtime._save(handle)
    if rc.runtime:
        rc.runtime.phase = 'STOPPING'
        failures = []
        for handle in handles:
            try:
                proof = rc.runtime.stop_and_remove(handle, deadline)
                worker.accept_exit_proof(proof, deadline=deadline)
                forced |= proof.forced
            except Exception as exc:
                failures.append(str(exc))
        if failures:
            rc.runtime.phase = 'BLOCKED_CLEANUP'
            raise BlockedCleanup('; '.join(failures))
    elif sdk_error:
        raise sdk_error
    if worker.has_readers:
        raise BlockedCleanup('policy readers remain; cannot reclaim images')
    remote_forced = False
    errors = []
    for owner in owners:
        try:
            remote_forced |= rc._external.close_worker(owner, deadline=deadline)
        except Exception as exc:
            errors.append(str(exc))
    if errors:
        if forced or remote_forced:
            rc.exit_code = 1
        raise BlockedCleanup('; '.join(errors))
    with rc._owned_lock:
        rc._owned.discard(worker)
        rc._confirmed_closed.add(worker)
    rc._runtime_groups.pop(worker, None)
    if forced or remote_forced:
        rc.exit_code = 1
        if rc.runtime:
            rc.runtime.cleanup_forced = True
        rc._emit(f'policy 强制清理已取得退出证明：{sdk_error or getattr(worker, "release_error", None) or "forced"}', 'warning')


def stop_policies(rc, deadline):
    failures = []
    try:
        if rc._record_reducer.close(deadline):
            failures.append('日志缩减进程需要强制清理')
    except Exception as exc:
        failures.append(str(exc))
    with rc._owned_lock:
        workers = list(rc._owned)
    for worker in workers:
        try:
            rc._close_worker(worker, deadline)
        except Exception as exc:
            failures.append(str(exc))
    if rc.runtime:
        try:
            rc.runtime.cleanup_owned(deadline, include_connectors=False)
        except Exception as exc:
            failures.append(str(exc))
    try:
        rc._save_globals(deadline)
    except Exception as exc:
        failures.append(f'global state 保存失败：{exc}')
    try:
        rc._close_globals(deadline, reclaim=not failures)
    except Exception as exc:
        failures.append(f'global state 清理失败：{exc}')
    if failures:
        raise BlockedCleanup("；".join(failures))


def stop_devices(rc, deadline):
    failures = []
    for close in (rc._close_connectors, rc._external.close):
        try:
            close(deadline=deadline)
        except Exception as exc:
            failures.append(str(exc))
    if failures:
        raise BlockedCleanup("；".join(failures))


@contextmanager
def _service(rc, name):
    # Independent services must still stop if an earlier one fails.
    try:
        yield
    except Exception as exc:
        rc.exit_code = 1
        rc._emit(f"{name}收尾失败：{exc}", "error")


def _stop_manager(rc, deadline):
    if rc._manager is not None and rc._manager.is_alive():
        rc._jobs.put(None)
        rc._manager.join(max(0., deadline - time.monotonic()))
        if rc._manager.is_alive():
            raise TimeoutError("生命周期线程没有退出，保留运行时所有权")


def close_unstarted(rc):
    """Stop all partially started services without waiting for a control loop."""
    rc._shutdown_deadline = deadline = rc._cleanup_deadline()
    rc._stop.set()
    try:
        with _service(rc, "自动录制"):
            rc._close_record_auto(deadline)
        with _service(rc, "生命周期线程"):
            _stop_manager(rc, deadline)
        with _service(rc, "设备"):
            rc.robot.close(deadline=deadline)
        with _service(rc, "外部租约"):
            rc._external.close(deadline=deadline)
        with _service(rc, "图像资源"):
            rc._pool.close()
        with _service(rc, "性能日志"):
            if not rc._performance.close(deadline):
                rc.exit_code = 1
        with _service(rc, "录制"):
            if rc._recorder.shutdown(deadline):
                rc.exit_code = 1
        if time.monotonic() > deadline:
            rc.exit_code = 1
    finally:
        rc._state = "stopped"
        try:
            rc.operations.cancel_pending("controller stopped")
        finally:
            rc.done.set()


def finish_services(rc, deadline):
    """Run on the control thread after both lifecycle jobs have settled."""
    with _service(rc, "自动录制"):
        rc._close_record_auto(deadline)
    with _service(rc, "监控"):
        rc.policy_monitors.close(wait=False)
    rc._connected = False
    with _service(rc, "图像资源"):
        rc._clear_finished_lease()
        if rc._observe_inflight and not rc._shutdown_failed:
            rc._observe_inflight[1].release()
            rc._observe_inflight = None
        rc._emit("policy 清理已结束，保留未确认读者的图像和恢复记录" if rc._shutdown_failed
                 else "policy 已退出，回收共享内存和通信")
        rc._pool.close()
        rc._record_frames.clear()
        if rc.runtime and rc._pool._bytes == 0:
            rc.runtime.forget_pool(rc._pool.pool_id)

    with _service(rc, "生命周期线程"):
        _stop_manager(rc, deadline)
        if rc.runtime:
            rc.runtime.release()
    rc._state = "stopped"
    with _service(rc, "命令回执"):
        rc.operations.cancel_pending("controller stopped", exclude=(*rc._exit_operations, *rc._tui_batches.batches))
    rc._emit("控制与 policy 已退出，等待日志写入收尾")
    with _service(rc, "性能日志"):
        if not rc._performance.close(deadline) or time.monotonic() > deadline:
            rc.exit_code = 1
    entry = dict(event='rc.exit', time=format_log_time(time.time()), level='info',
                 exit_code=rc.exit_code, exit_operations=list(rc._exit_operations),
                 message=("安全退出完成，退出码 0" if rc.exit_code == 0 else
                          f"退出完成，存在强制终止或清理错误，退出码 {rc.exit_code}"))
    if rc._recorder.shutdown(deadline, final_entry=entry) or time.monotonic() > deadline:
        rc.exit_code = 1
