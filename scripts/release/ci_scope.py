"""Select PR checks from a merge-base diff. Every subprocess receives argv directly."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[2]
# Some public boundaries span modules with names different from their tests.
BOUNDARIES = {
    'chain_management': ('chain_config', 'chain_controller', 'instance_save'),
    'connector': ('connector_proxy', 'connector_control', 'observation_freshness'),
    'connector_control': ('connector_rejection', 'example_simulation'),
    'connector_lifecycle': ('connector_switch', 'connector_loss', 'connector_close_retry'),
    'connector_runtime': ('connector_startup_deadline', 'connector_connections'),
    'config': ('config_buffer', 'connector_profiles'),
    'config_paths': ('config_export', 'setup_config'),
    'direct': ('control_ownership', 'mcp'),
    'direct_commands': ('mcp', 'command_boundaries_v2'),
    'direct_config': ('mcp', 'config_buffer'),
    'global_state_config': ('global_state', 'global_state_review'),
    'global_state_control': ('global_state_controller', 'global_state_failures'),
    'global_state_file': ('global_state_recovery',),
    'lifecycle_service': ('lifecycle_messages', 'controller_runtime'),
    'lifecycle_types': ('lifecycle_messages',),
    'mcp_config': ('mcp', 'web_mcp_guards'),
    'mcp_server': ('mcp', 'mcp_management', 'web_mcp_guards'),
    'performance': ('performance_logging', 'performance_transport'),
    'preview': ('live_preview',),
    'policy_capabilities': ('policy_catalog_queries', 'policy_commands'),
    'recording_control': ('recording_controller', 'recording_faults'),
    'recording_handoff': ('recording_isolation', 'recording_writer'),
    'recording_images': ('recording_image_refs',),
    'recording_reduce': ('record_reduce', 'recording_mkv_reduce'),
    'scheduling': ('connector_cadence', 'periodic_hold'),
    'secret_config': ('policy_secrets', 'history_secret_envelopes'),
    'snapshots': ('snapshot',),
    'tui_ipc': ('tui_process', 'tui_process_terminal'),
    'recording': ('recording_writer', 'recording_schema'),
    'recording_ingress': ('recording_hooks', 'recording_isolation'),
    'buffer': ('connector_buffer', 'config_buffer', 'action_annotations'),
    'chain_process': ('native_chain_process', 'chain_controller'),
    'member_reload': ('chain_controller', 'policy_reload_command'),
    'external': ('external_resources', 'context_binding_rc', 'example_reader'),
    'host_client': ('host_transport', 'host_health_controller'),
    'terminal_batches': ('tui_batches', 'mcp_tui_command', 'example_tui_batches', 'control_edges'),
    'operations': ('tui_batches', 'mcp_tui_command', 'policy_secrets', 'control_edges'),
    'policy_configuration': ('example_configure_v2', 'configure_protocol'),
    'safety': ('connector_safety_runtime', 'config_buffer'),
    'safety_config': ('connector_safety', 'connector_safety_runtime'),
    'shutdown': ('controller_runtime', 'recording_signal', 'tui_batches'),
    'test_scope': ('release_ci', 'policy_local_layout'),
    'controller': ('lifecycle_messages', 'example_controller', 'control_edges',
                   'connector_rejection', 'observation_freshness'),
    'release_state': ('release_rollback', 'release_upgrade'),
    'policy_sources': ('external_policy_sources', 'instance_save'),
    'policy_catalog': ('policy_catalog_v3', 'external_policy_sources', 'policy_catalog_queries'),
    'policy_setup': ('external_policy_sources',),
    'policy_migrations': ('policy_migrations',),
    'config_files': ('setup_config', 'policy_migrations'),
    'deployment_profile': ('deployment_modes',),
    'events': ('policy_events',),
    'render_verification': ('release_ci',),
    'ci_scope': ('release_ci',),
    'upgrade': ('release_rollback', 'release_upgrade'),
}


PATH_TESTS = {
    # A change to a shared fixture should exercise its consumers in isolation.
    'tests/camera_robot_helpers.py': ('qwen35_worker', 'a2_optimized_worker'),
    'tests/chain_helpers.py': ('chain_config', 'chain_controller'),
    'tests/chain_controller_helpers.py': ('chain_controller', 'policy_results_chain'),
    'tests/chain_worker_helpers.py': ('native_chain_process', 'runtime_finish_chain'),
    'tests/command_helpers.py': ('command_worker', 'command_controller'),
    'tests/configure_helpers.py': ('configure_protocol', 'config_export'),
    'tests/connector_control_helpers.py': ('connector_control', 'connector_switch', 'connector_transport'),
    'tests/connector_proxy_helpers.py': ('connector_close_retry', 'connector_safety'),
    'tests/example_policy_helpers.py': ('example_policy', 'example_tables'),
    'tests/internvla_maas_helpers.py': ('internvla_maas_runtime', 'internvla_maas_timing'),
    'tests/lift2_helpers.py': ('connector_lift2', 'connector_debug_timing'),
    'tests/llm_direction_helpers.py': ('llm_direction', 'llm_providers'),
    'tests/logging_helpers.py': ('rc_logging', 'statusbar_connector'),
    'tests/mcp_helpers.py': ('mcp_local', 'mcp_management'),
    'tests/openwam_helpers.py': ('openwam_maas', 'openwam_maas_monitor'),
    'tests/pi05_task_helpers.py': ('pi05_task_controls', 'pi05_alignment'),
    'tests/pi05_worker_helpers.py': ('pi05_lift2_worker', 'pi05_task_worker'),
    'tests/qwen_helpers.py': ('qwen35_runtime', 'qwen35_worker'),
    'tests/recording_data_helpers.py': ('recording_writer', 'recording_mkv_reduce'),
    'tests/recording_helpers.py': ('recording_controller', 'recording_isolation'),
    'tests/recording_worker_helpers.py': ('recording_hooks', 'result_readiness'),
    'tests/release_helpers.py': ('deployment_modes', 'release_rollback'),
    'tests/robot_helpers.py': ('robots', 'robot_modes', 'connector_debug_timing'),
    'tests/ros_helpers.py': ('example_ros', 'ros_controller_integration'),
    'tests/runtime_helpers.py': ('runtime_manager', 'controller_runtime'),
    'tests/runtime_worker_helpers.py': ('runtime_pause', 'runtime_finish'),
    'tests/setup_helpers.py': ('setup_config', 'setup_dynamic', 'policy_catalog_v3'),
    'tests/tui_helpers.py': ('tui', 'help_tui', 'table_tui', 'tui_input_assistance'),
    'tests/worker_helpers.py': ('process', 'example_worker', 'policy_monitor_worker', 'completion_service'),
    'tests/policy_v2_helpers.py': ('policy_v2_review', 'policy_v2_offline'),
    'tests/connector_helpers.py': ('connector_control', 'connector_profiles'),
    'tests/conftest.py': ('tui_batches', 'example_worker', 'release_ci'),
    'tests/host_helpers.py': ('host_transport', 'example_worker'),
    'tests/controller_helpers.py': ('controller', 'connector_control', 'policy_results'),
    'tests/example_helpers.py': ('example_controller', 'example_tui_batches'),
    'tests/source_helpers.py': ('release_ci', 'policy_local_layout'),
    'tests/chunk_helpers.py': ('pi05_alignment', 'qwen35_runtime'),
    'tests/config_helpers.py': ('config_buffer', 'example_controller'),
    'packages/policy-sdk/src/rc_policy_sdk/actions.py': ('mixed_actions', 'action_annotations', 'connector_buffer'),
    'packages/policy-sdk/src/rc_policy_sdk/results.py': ('mixed_actions', 'action_annotations'),
}
CONNECTORS = {'acone': 'connector_acone_split', 'lift2': 'connector_lift2', 'mock': 'connector_drivers'}
SIMULATION_CHECKS = ('connector_mujoco', 'simulation_assets', 'simulation_session',
                     'simulation_images', 'example_simulation')
CONNECTOR_SDK = {
    'client': ('connector_client', 'connector_transport'), 'actions': ('connector_safety', 'connector_control'),
    'command_process': ('connector_command_process',), 'images': ('connector_transport', 'connector_proxy'),
}
BROWSER_TESTS = {
    'src/components/AppShell.vue': ('workspace', 'theme'), 'src/router.ts': ('monitor', 'poses'),
    'src/components/CommandPalette.vue': ('workspace',), 'src/components/ControlIcon.vue': ('workspace',),
    'src/components/RuntimeOverview.vue': ('workspace',), 'src/components/AgentHistory.vue': ('workspace',),
    'src/style.css': ('workspace', 'theme'), 'src/theme.css': ('theme',),
    'src/glass.css': ('dictation', 'streaming'), 'src/pose.css': ('poses',),
    'src/lib/pose/': ('poses',), 'src/stores/pose.ts': ('poses', 'workspace'),
    'src/lib/pose/comparison.ts': ('workspace',),
    'src/components/PoseChart.vue': ('poses',), 'src/views/PoseView.vue': ('poses', 'workspace'),
    'src/lib/camera': ('exports', 'monitor'), 'src/stores/camera.ts': ('exports', 'monitor'),
    'src/components/CameraTile.vue': ('monitor', 'workspace'), 'src/views/MonitorView.vue': ('monitor', 'workspace'),
    'src/lib/camera-request.ts': ('workspace', 'sage-text'),
    'src/lib/shared-feed.ts': ('poses', 'monitor'), 'src/stores/control.ts': ('direct', 'monitor'),
    'src/lib/command': ('direct',), 'src/components/CommandComposer.vue': ('direct', 'dictation', 'workspace'),
    'src/components/AiTranscript.vue': ('streaming',), 'src/lib/client-config.ts': ('direct', 'sage-text'),
    'src/lib/agent-activity.ts': ('workspace',), 'src/lib/agent-prompt.ts': ('sage-text',),
    'live-session.mjs': ('live',),
    'src/lib/mcp.ts': ('direct', 'agent'), 'src/lib/agent': ('agent',),
    'src/lib/live-': ('live',), 'src/stores/theme.ts': ('theme',),
    'playwright.config.ts': ('monitor',),
}


def browser_specs(changes):
    specs = set()
    for name in changes:
        if name == 'tests/webui_harness.py':
            specs.add('tests/e2e/monitor.spec.ts')
        if not name.startswith('webui/'):
            continue
        path = name.removeprefix('webui/')
        if re.fullmatch(r'tests/e2e/[\w.-]+\.spec\.ts', path) and (ROOT / name).is_file():
            specs.add(path)
        for prefix, tests in BROWSER_TESTS.items():
            if path.startswith(prefix):
                specs.update(f'tests/e2e/{test}.spec.ts' for test in tests)
    return sorted(specs)


def select(changes):
    core, policies = set(), set()
    sdk = web = False
    for name in changes:
        path = Path(name)
        if name.startswith(('docs/', 'release/verification/')) or path.suffix == '.md':
            continue
        if name.startswith('webui/') or name == 'tests/webui_harness.py':
            web = True
            continue
        if name.startswith('policy/') and len(path.parts) >= 3:
            source = path.parts[1]
            if not re.fullmatch(r'[A-Za-z0-9_-]+', source):
                raise ValueError(f'invalid policy directory: {source!r}')
            if (ROOT / 'policy' / source / 'main.py').is_file():
                policies.add(source)
            else:
                core.add('tests/test_policy_catalog_v3.py')
            continue
        core.update(f'tests/test_{test}.py' for test in PATH_TESTS.get(name, ()))
        if name.startswith('tests/') and path.name.startswith('test_') and (ROOT / path).is_file():
            core.add(name)
            continue
        if (name.startswith(('packages/simulation-common/', 'connector/mujoco/'))
                or name in ('scripts/mujoco_native.py', 'scripts/prepare_simulation.py',
                            'scripts/verify_simulation.py', 'tests/mujoco_engine_cases.py',
                            'tests/simulation_helpers.py', 'tests/simulation_stub.py')):
            core.update(f'tests/test_{test}.py' for test in SIMULATION_CHECKS)
            if name.startswith('packages/simulation-common/'):
                core.update(('tests/test_acone_kinematics.py', 'tests/test_connector_isaacsim.py'))
            if name.startswith('connector/'):
                core.add('tests/test_sdk_wire_conformance.py')
            continue
        if name.startswith(('schemas/', 'policy-contract-tests/')):
            sdk = True
        if name.startswith('packages/policy-sdk/'):
            sdk = True
            if name == 'packages/policy-sdk/src/rc_policy_sdk/testing_direct.py':
                # Only source-owned tests use this module, and all bundles
                # using it must still work independently with the built wheel.
                policies.update(test.parents[1].name for test in (ROOT / 'policy').glob('*/tests/test_direct_contract.py')
                                if 'rc_policy_sdk.testing_direct' in test.read_text())
            else:
                policies.update(('example', 'hold'))
        is_release = name.startswith(('scripts/release/', 'release/', '.github/workflows/', 'policy-contract-tests/'))
        if is_release:
            core.update(('tests/test_release_ci.py', 'tests/test_release_upgrade.py'))
        if not name.startswith(('src/', 'packages/', 'scripts/', 'connector/', 'docker/', 'requirements/')) and not is_release:
            if name in ('pyproject.toml', 'compose.yaml', 'compose.release.yaml', 'setup.sh'):
                core.add('tests/test_deployment_modes.py')
            continue
        if name.startswith(('packages/connector-sdk/', 'connector/')):
            core.add('tests/test_sdk_wire_conformance.py')
            targets = ((CONNECTORS[path.parts[1]],) if name.startswith('connector/') and path.parts[1] in CONNECTORS
                       else CONNECTOR_SDK.get(path.stem, ('connector_transport',)))
            core.update(f'tests/test_{test}.py' for test in targets)
            continue
        exact = f'tests/test_{path.stem}.py'
        if (ROOT / exact).is_file():
            core.add(exact)
        matches = BOUNDARIES.get(path.stem, ()) if name.startswith(('src/robot_control/', 'scripts/')) else ()
        core.update(f'tests/test_{test}.py' for test in matches)
        if name.startswith('packages/policy-sdk/'):
            core.update(('tests/test_sdk_wire_conformance.py', 'tests/test_policy_v2_offline.py',
                         'tests/test_policy_v2_review.py'))
        elif name not in PATH_TESTS and not matches and not (ROOT / exact).is_file() and not is_release:
            core.add('tests/test_example_controller.py')
    missing = sorted(test for test in core if not (ROOT / test).is_file())
    if missing:
        raise ValueError(f'CI refers to missing tests: {missing}')
    return {'core': sorted(core), 'policies': sorted(policies), 'web': web, 'sdk': sdk}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('base', help='merge base or target commit')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    raw = subprocess.check_output(['git', 'diff', '--name-only', '-z', '--no-renames', f'{args.base}...HEAD', '--'], cwd=ROOT)
    changes = [os.fsdecode(item) for item in raw.split(b'\0') if item]
    selected = dict(select(changes), specs=browser_specs(changes))
    if args.output:
        with args.output.open('a') as out:
            for key, value in selected.items():
                print(key + '=' + json.dumps(value, separators=(',', ':')), file=out)
    else:
        print(json.dumps(selected, indent=2))


if __name__ == '__main__':
    main()
