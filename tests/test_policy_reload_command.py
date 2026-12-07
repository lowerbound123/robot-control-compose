"""Reload effects exercise real worker exit/initialization and controller receipts."""
from config_helpers import connector_config
import json
import sys

import pytest

from rc_policy_sdk.commands import command_specs
from robot_control.controller import RobotController
from host_helpers import LocalPolicyProcess as PolicyProcess
from connector_helpers import MockRobot
from test_controller import until
from test_command_controller import completed

SOURCE = '''
import json, os, time
from pathlib import Path
from rc_policy_sdk import BasePolicy, PolicyCapabilities
class Policy(BasePolicy):
    capabilities = PolicyCapabilities(configure=True)
    def configure(self, candidate, key, value, callback):
        if key != 'params.hot': raise ValueError('unsupported configuration key')
        candidate['params']['hot'] = json.loads(value)
    def initialize(self, config, *, services):
        super().initialize(config, services=services)
        self.root = Path(config['params']['root'])
        model = json.loads(Path(config['params']['model_config_path']).read_text())
        self.name, self.pid = model['name'], os.getpid()
        with (self.root / 'events').open('a') as f: f.write('load:' + self.name + '\\n')
        time.sleep(model.get('load_delay', 0))
        if model.get('fail'): raise ValueError('new model initialization failed')
    def step(self, state, action_chunk, images, *, call): return self.make_result([[.01] * 14])
    def reset(self): (self.root / 'reset').touch()
    def close(self):
        if hasattr(self, 'name'):
            with (self.root / 'events').open('a') as f: f.write('release:' + self.name + '\\n')
    def current(self): return {'name': self.name, 'pid': self.pid}
    def switch_model(self, value):
        path = Path(value).resolve()
        model = json.loads(path.read_text())
        if model.get('invalid'): raise ValueError('invalid model configuration')
        (self.root / 'validating').touch()
        time.sleep(model.get('validation_delay', 0))
        return {'params.model_config_path': str(path)}
    def patch(self, value): return json.loads(value)
    def wait_command(self): time.sleep(.18)
'''


@pytest.fixture
def reload_controller(tmp_path, request):
    root = tmp_path / "policy" / "first"
    root.mkdir(parents=True)
    model = root / "model.json"
    model.write_text(json.dumps({"name": "old"}))
    (root / "main.py").write_text(SOURCE)
    (root / "main.py").with_name("compose.yaml").write_text("services:\n  policy:\n    image: fixture:local\n")
    config = {"schema_version": 3, "id": "first",
              "execution": {"mode": "sync", "call_every_actions": 1, "control_mode": "qpos"},
              "params": {"root": str(root), "model_config_path": str(model), "hot": 1, "nested": {"leaf": 1}},
              "hot_reloadable": ["params.hot"], "tui_commands": {
                  "switch-model": {"handler": "switch_model", "args": ["str"], "timeout_s": .2, "effect": "reload_policy"},
                  "patch": {"handler": "patch", "args": ["str"], "effect": "reload_policy"},
                  "current": {"handler": "current", "args": []},
                  "wait-command": {"handler": "wait_command", "args": []}}}
    (root / "policy.yaml").write_text(json.dumps(config))
    rc = {"schema_version": 3, "frequency_hz": 100, "policy_directory": "policy", "startup_policy": "first",
          "robot": {"connector": "body"}, "safety": {"enabled": False, "reference_frequency_hz": 50, "max_delta_per_step": [.1]*14},
          "reset_qpos": [0]*14, "outputs_directory": "outputs",
          "timeouts": {"initialize_s": getattr(request, "param", 3), "inference_s": .1, "release_s": .3}}
    path = tmp_path / "rc.yaml"
    path.write_text(json.dumps(connector_config(rc)))
    def factory(*args, **kwargs): return PolicyProcess(*args, python_command=[sys.executable], **kwargs)
    controller = RobotController(path, robot=MockRobot(), process_factory=factory)
    controller.start()
    try:
        try:
            until(lambda: controller.status()["state"] == "paused" and controller._worker is not None, 5)
        except AssertionError:
            pytest.fail(str(controller.read_events()))
        yield controller, root, model
    finally:
        controller.submit("exit")
        assert controller.done.wait(10)


@pytest.mark.parametrize("effect", ["reload_policy", "reload_all_policy"])
def test_reload_effect_manifest_is_preserved_and_unknown_effect_rejected(effect):
    spec = {"handler": "change", "args": [], "effect": effect}
    assert command_specs({"tui_commands": {"change": spec}})["change"]["effect"] == effect
    with pytest.raises(ValueError):
        command_specs({"tui_commands": {"change": {**spec, "effect": "restart_robot"}}})


def test_same_path_forces_new_model_exit_then_initialize_and_paused_receipt(reload_controller):
    controller, root, model = reload_controller
    old_worker = controller._worker
    old_pid = completed(controller, controller.submit("policy first current"))["result"]["pid"]
    completed(controller, controller.submit("resume"))
    until(lambda: controller.status()["consumed"] > 1)
    (root / "reset").unlink()
    model.write_text(json.dumps({"name": "new", "load_delay": .4}))
    call = controller.submit(f"policy first switch-model {model}")
    until(lambda: "load:new" in (root / "events").read_text())
    assert controller.get_operation(call)["status"] == "running"
    assert not old_worker.alive
    result = completed(controller, call)
    assert result["status"] == "succeeded"
    assert result["operation_id"] == call
    assert controller.status()["state"] == "paused"
    assert controller.registry.get("first").version == 2
    assert not (root / "reset").exists()
    current = completed(controller, controller.submit("policy first current"))["result"]
    assert current["name"] == "new" and current["pid"] != old_pid
    assert (root / "events").read_text().splitlines() == ["load:old", "release:old", "load:new"]


def test_cancel_during_new_initialize_does_not_commit_late_ready(reload_controller):
    controller, root, model = reload_controller
    old = controller._worker
    model.write_text(json.dumps({'name':'candidate', 'load_delay':.4}))
    reload_id = controller.submit(f'policy first switch-model {model}')
    until(lambda: 'load:candidate' in (root / 'events').read_text())
    completed(controller, controller.submit('pause'))
    assert completed(controller, reload_id)['status'] == 'cancelled'
    assert old.cleanup_confirmed and controller._worker is None
    assert controller.registry.get('first').version == 1
    assert controller.status()['retry_reload_command'] == 'policy first retry'
    assert completed(controller, controller.submit('policy first retry'))['status'] == 'succeeded'


@pytest.mark.parametrize("patch", [{}, [], {"params.missing": 1}, {"params.hot": 2}, {"id": "other"},
                                  {"execution.call_every_actions": 2}, {"params.nested": {}}, {"params.model_config_path": {}}])
def test_invalid_reload_patch_preserves_worker(reload_controller, patch):
    import shlex
    controller, root, _ = reload_controller
    worker = controller._worker
    result = completed(controller, controller.submit("policy first patch " + shlex.quote(json.dumps(patch))))
    assert result["status"] == "failed"
    assert controller._worker is worker and worker.alive
    assert controller.registry.get("first").version == 1
    assert (root / "events").read_text().splitlines() == ["load:old"]


def test_handler_validation_failure_preserves_old_model(reload_controller):
    controller, root, model = reload_controller
    model.write_text(json.dumps({"invalid": True}))
    worker = controller._worker
    assert completed(controller, controller.submit(f"policy first switch-model {model}"))["status"] == "failed"
    assert controller._worker is worker and worker.alive
    assert completed(controller, controller.submit("policy first current"))["result"]["name"] == "old"


@pytest.mark.parametrize("interruption", ["pause", "take", "exit"])
def test_result_after_control_interruption_cannot_reload(reload_controller, interruption):
    controller, root, model = reload_controller
    worker = controller._worker
    model.write_text(json.dumps({"name": "new", "validation_delay": .15}))
    call = controller.submit(f"policy first switch-model {model}")
    until(lambda: (root / "validating").exists())
    completed(controller, (controller.submit_control(interruption) if interruption in ("take", "return") else controller.submit(interruption)))
    assert completed(controller, call)["status"] == "cancelled"
    assert "load:new" not in (root / "events").read_text()
    if interruption != "exit": assert controller._worker is worker and worker.alive


def test_reload_is_rejected_during_mcp_takeover_and_queued_before_take(reload_controller):
    controller, root, model = reload_controller
    with controller._lock:
        call = controller.submit(f"policy first switch-model {model}")
        take = controller.submit_control("take")
    completed(controller, take)
    assert completed(controller, call)["status"] == "cancelled"
    assert completed(controller, controller.submit(f"policy first switch-model {model}"))["status"] == "failed"
    assert not (root / "validating").exists()


@pytest.mark.parametrize("reload_controller, model_config", [(3, {"name": "bad", "fail": True}),
                                                              (.5, {"name": "slow", "load_delay": 2})], indirect=["reload_controller"])
def test_new_initialization_failure_or_timeout_faults_without_rollback(reload_controller, model_config):
    controller, root, model = reload_controller
    worker = controller._worker
    model.write_text(json.dumps(model_config))
    result = completed(controller, controller.submit(f"policy first switch-model {model}"), 7)
    assert result["status"] == "failed"
    assert controller.status()["state"] == "fault"
    assert not worker.alive
    assert controller.registry.get("first").version == 1
    assert (root / "events").read_text().count("load:old") == 1
    assert controller.status()['retry_reload_instance'] == 'first'
    model.write_text(json.dumps({"name": "repaired"}))
    assert completed(controller, controller.submit('policy first retry'), 7)['status'] == 'succeeded'
    assert completed(controller, controller.submit('policy first current'))['result']['name'] == 'repaired'


@pytest.mark.parametrize('effect', ['reload_policy', 'reload_all_policy', None])
def test_rc_checks_ready_v2_only_for_manifests_with_effects(tmp_path, effect):
    from robot_control.process import PolicyProcess
    spec = {'args': [], 'handler': 'handler'}
    if effect:
        spec['effect'] = effect
    proc = PolicyProcess(tmp_path, {'id':'old', 'tui_commands':{'inspect':spec}}, host_socket='/unused')
    proc._receive({'runtime_id':'one', 'event':{'type':'ready', 'tui_commands':True,
                                               'tui_command_effects':['reload_policy']}})
    assert proc._ready is (effect is None)
    if effect:
        assert effect in proc._failure


def test_new_worker_rejects_old_host_before_initializing_model(reload_controller):
    import socket, threading, uuid
    from rc_policy_sdk.worker import run_session
    from rc_policy_sdk.wire import send_message, receive_message
    controller, root, _ = reload_controller
    client, server = socket.socketpair()
    thread=threading.Thread(target=run_session,args=(server,root,'rc_test_'+uuid.uuid4().hex))
    thread.start()
    try:
        send_message(client, {'type':'initialize','config_version':1,'config':controller.registry.get('first').config,
                              'tui_command_effects':['reload_policy']})
        response=receive_message(client)
        assert response['type']=='error' and 'reload_policy' in response['error']
        assert (root/'events').read_text().splitlines()==['load:old']
    finally:
        client.close();thread.join(2)
    assert not thread.is_alive()


def test_reload_validation_timeout_kills_worker_and_never_loads_new_model(reload_controller):
    controller, root, model = reload_controller
    worker = controller._worker
    model.write_text(json.dumps({"name": "new", "validation_delay": 2}))
    result = completed(controller, controller.submit(f"policy first switch-model {model}"))
    assert result["status"] == "failed" and "timeout" in result["error"]
    until(lambda: controller._worker is None, 8)
    assert not worker.alive
    assert "load:new" not in (root / "events").read_text()
    assert controller.status()["state"] == "paused"


def test_explicit_switch_during_validation_cannot_apply_stale_reload(reload_controller):
    controller, root, model = reload_controller
    model.write_text(json.dumps({"name": "new", "validation_delay": .15}))
    call = controller.submit(f"policy first switch-model {model}")
    until(lambda: (root / "validating").exists())
    switched = controller.submit("policy switch first")
    assert completed(controller, switched)["status"] == "succeeded"
    assert completed(controller, call)["status"] == "cancelled"
    assert controller.registry.get("first").version == 2
    assert (root / "events").read_text().count("load:new") == 1


def test_multiple_reload_results_only_apply_one_lifecycle(reload_controller):
    controller, root, model = reload_controller
    model.write_text(json.dumps({"name": "new", "validation_delay": .12}))
    with controller._lock:
        calls = [controller.submit(f"policy first switch-model {model}") for _ in range(2)]
    results = [completed(controller, call)["status"] for call in calls]
    assert sorted(results) == ["cancelled", "succeeded"]
    assert controller.registry.get("first").version == 2
    assert (root / "events").read_text().count("load:new") == 1


def test_hot_config_lifecycle_cancels_reload_result_from_previous_version(reload_controller):
    controller, root, model = reload_controller
    worker = controller._worker
    # The hot transaction must have enough time to drain the active validator.
    worker.inference_timeout_s = 1
    model.write_text(json.dumps({"name": "new", "validation_delay": .15}))
    call = controller.submit(f"policy first switch-model {model}")
    until(lambda: (root / "validating").exists())
    update = controller.submit("policy first config set params.hot 2")
    assert completed(controller, update)["status"] == "succeeded"
    assert completed(controller, call)["status"] == "cancelled"
    assert controller._worker is worker and worker.alive
    assert worker.config_version == controller.registry.get("first").version == 2
    assert "load:new" not in (root / "events").read_text()


def test_failed_reload_dispatch_releases_pending_snapshot(reload_controller):
    controller, _, model = reload_controller
    worker = controller._worker
    # Reproduce a worker gate rejection after UI acceptance, e.g. a lifecycle
    # gate sent by an earlier operation. Failed receipts must retain no request.
    with controller._lock:
        worker.stop_commands()
        call = controller.submit(f"policy first switch-model {model}")
    assert completed(controller, call)["status"] == "failed"
    assert call not in controller._policy_reloads
    worker.resume_commands()
    assert completed(controller, controller.submit("policy first current"))["result"]["name"] == "old"
