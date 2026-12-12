import json

import pytest
from config_helpers import read_config
from controller_helpers import FakeProcess, until
from runtime_helpers import manager


class RuntimeWorker(FakeProcess):
    release_error = None
    supports_commands = False
    supports_observe = False
    def stop_commands(self): pass
    def resume_commands(self): pass
    def close(self, *, deadline=None):
        if self.config['params'].get('release_fail'):
            raise RuntimeError('SDK release failed')
        return super().close()
    def start(self, cancel_event=None):
        super().start(cancel_event)
        if self.config['params'].get('init_fail'):
            raise RuntimeError('initialize failed')
    def accept_exit_proof(self, proof, *, deadline=None):
        assert proof.authority is self.kwargs['exit_authority']
        assert proof.container_id == self.kwargs['endpoint'].container_id
        self.alive=False
        self.closed=True


@pytest.fixture
def runtime_controller(setup_controller):
    controller,robot,root=setup_controller
    runtime,engine=manager(root)
    runtime.wait_ready=lambda *a:None
    controller.runtime=runtime
    controller.process_factory=RuntimeWorker
    controller._external.deployment_id='deployment1'
    for path in (root/'policy').glob('*/compose.yaml'):
        path.write_text(json.dumps({'services':{'policy':{'image':'fixture:local'}}}))
    return controller,engine,root


def ready(case):
    controller,engine,root=case
    controller.start()
    until(lambda:controller.status()['policy']=='first')
    return controller,engine,root


def operation(controller,command,expected='succeeded'):
    receipt=controller.submit_control(command) if command in ("take", "return") else controller.submit(command)
    until(lambda:controller.get_operation(receipt)['status'] in ('succeeded','failed','cancelled'),8)
    result=controller.get_operation(receipt)
    assert result['status']==expected,result
    return result


def test_old_container_removed_before_same_policy_new_create(runtime_controller):
    controller,engine,_=ready(runtime_controller)
    old=controller._worker
    before=len(engine.events)
    operation(controller,'policy switch first')
    assert controller._worker is not old
    kinds=[kind for kind,_ in engine.events[before:]]
    removed=[index for index,kind in enumerate(kinds) if kind in ('stop','rm')]
    created=[index for index,kind in enumerate(kinds) if kind=='create']
    assert created and removed, kinds
    assert max(removed) < min(created), kinds
    assert controller.status()['state']=='paused'


def test_sdk_failure_still_removes_container_and_preserves_forced_fact(runtime_controller):
    controller,engine,_=ready(runtime_controller)
    controller._worker.config['params']['release_fail']=True
    before=len(engine.events)
    operation(controller,'policy switch second')
    kinds=[kind for kind,_ in engine.events[before:]]
    removed=[index for index,kind in enumerate(kinds) if kind in ('stop','rm')]
    created=[index for index,kind in enumerate(kinds) if kind=='create']
    assert created and removed, kinds
    assert max(removed) < min(created), kinds
    assert controller.exit_code==1
    assert controller.status()['runtime']['cleanup_forced']


def test_new_initialize_failure_cleans_container_and_leaves_empty(runtime_controller):
    controller,engine,root=ready(runtime_controller)
    path=root/'policy/second/policy.yaml';value=read_config(path);value['params']['init_fail']=True;path.write_text(json.dumps(value))
    operation(controller,'policy switch second','failed')
    assert not engine.containers
    assert controller.status()['policy'] is None
    assert controller.status()['runtime']['phase']=='FAULT_EMPTY'


def test_unconfirmed_cleanup_blocks_new_group_and_keeps_mcp_owner(runtime_controller):
    controller,engine,_=ready(runtime_controller)
    operation(controller,'take')
    # A daemon failure after static preparation cannot be mistaken for exit.
    original=controller.runtime.stop_and_remove
    def fail(*a):raise RuntimeError('daemon lost during cleanup')
    controller.runtime.stop_and_remove=fail
    operation(controller,'policy switch second','failed')
    assert len(engine.containers)==1
    assert controller.status()['runtime']['phase']=='BLOCKED_CLEANUP'
    assert controller.control_owner=='mcp'
    controller.runtime.stop_and_remove=original


def test_chain_intersection_is_destroyed_and_each_occurrence_has_a_container(runtime_controller):
    controller,engine,root=ready(runtime_controller)
    directory=root/'policy/default_chain';directory.mkdir()
    path=directory/'policy.yaml';path.write_text(json.dumps(dict(schema_version=3,kind='chain',policies=['first','second','first'])))
    operation(controller,'policy switch default_chain')
    assert len(engine.containers)==3
    old_ids=set(engine.containers)
    operation(controller,'policy switch default_chain')
    assert not old_ids & set(engine.containers)
    removed=[i for i,e in enumerate(engine.events) if e[0]=='rm' and e[1] in old_ids]
    created=[i for i,e in enumerate(engine.events) if e[0]=='create' and e[1] in engine.containers]
    assert max(removed)<min(created)


def test_anchor_change_stops_old_group_and_blocks_new_start(runtime_controller):
    from robot_control.runtime_manager import BlockedInfrastructure
    controller,engine,_=ready(runtime_controller)
    def broken(deadline, **kwargs):raise BlockedInfrastructure('anchor changed')
    controller.runtime.check_infrastructure=broken
    operation(controller,'policy switch second','failed')
    assert controller.status()['runtime']['phase']=='BLOCKED_INFRA'
    assert not engine.containers
    assert controller.status()['policy'] is None


def test_failed_startup_recovery_blocks_manual_switch(runtime_controller):
    controller,engine,_=runtime_controller
    def unavailable(*args,**kwargs):raise RuntimeError('external reader unavailable')
    controller._external.recover=unavailable
    controller.start()
    until(lambda:controller.status()['state']=='fault')
    assert controller.status()['runtime']['phase']=='BLOCKED_CLEANUP'
    operation(controller,'policy switch second','failed')
    assert not engine.containers


def test_missing_external_network_preserves_old_policy_and_allows_retry(runtime_controller):
    controller, engine, root = ready(runtime_controller)
    path = root / 'policy/second/compose.yaml'
    model = json.loads(path.read_text())
    model['networks'] = {'model': {'external': True, 'name': 'openwam-main_default'}}
    model['services']['policy']['networks'] = {'model': {}}
    path.write_text(json.dumps(model))
    before = list(engine.events)
    failure = operation(controller, 'policy switch second', 'failed')
    assert 'openwam-main_default' in failure['error']
    assert controller.status()['policy'] == 'first' and engine.events == before
    engine.networks.add('openwam-main_default')
    operation(controller, 'policy switch second')
    assert controller.status()['policy'] == 'second'


def test_compose_failure_outputs_verbatim_stderr_before_blocked_cleanup(runtime_controller, monkeypatch):
    import os
    from robot_control.runtime_manager import docker_command

    controller, engine, root = ready(runtime_controller)
    raw = 'compose create failed\n{"api_key":"fixture-value"}\n'
    binary = root / 'docker'
    binary.write_text('#!/bin/sh\ncat >&2 <<\'END\'\n' + raw + 'END\nexit 1\n')
    binary.chmod(0o755)
    monkeypatch.setenv('PATH', str(root) + os.pathsep + os.environ['PATH'])

    def run(args, **options):
        if 'create' in args:
            return docker_command(args, compose_stderr=controller._emit_compose_stderr, **options)
        return engine(args, **options)

    controller.runtime.runner = run
    result = operation(controller, 'policy switch second', 'failed')
    assert 'create outcome unknown' in result['error']
    assert controller.status()['runtime']['phase'] == 'BLOCKED_CLEANUP'
    assert any(entry['message'] == raw for entry in controller.read_events()['events'])
