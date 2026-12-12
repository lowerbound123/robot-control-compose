"""CI selects only relevant checks and binds evidence to an exact candidate."""
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts' / 'release'))
from ci_scope import browser_specs, select
from render_verification import evidence, report


def test_changes_select_local_policy_and_only_affected_core():
    scope = select(['policy/pi05_lift2/main.py', 'docs/setup.md'])
    assert scope['policies'] == ['pi05_lift2'] and not scope['core'] and not scope['web']
    scope = select(['src/robot_control/recording_writer.py', 'webui/src/App.vue'])
    assert 'tests/test_recording_writer.py' in scope['core'] and scope['web']
    assert select(['docs/release.md']) == {'core': [], 'policies': [], 'web': False, 'sdk': False}


def test_report_rejects_changed_manifest_and_retains_skip_reason(tmp_path):
    manifest = tmp_path / 'manifest.json'
    manifest.write_text(json.dumps({'release_id': 'r', 'git_sha': 'a' * 40, 'source_dirty': False,
                                    'components': [{'name': 'policy/example', 'image_digest': 'sha256:' + 'b' * 64}]}))
    results = tmp_path / 'evidence'
    results.mkdir()
    junit = tmp_path / 'result.xml'
    xml = '<testsuite><testcase name="gate"><skipped message="no device"/></testcase></testsuite>'
    row = evidence(manifest, results, 'core-images', [sys.executable, '-c',
                   'from pathlib import Path; import sys; Path(sys.argv[1]).write_text(sys.argv[2])', str(junit), xml], junit)
    assert row['status'] == 'skip' and 'no device' in row['reason']
    summary = report(manifest, results)
    assert 'no device' in summary and 'not-run' in summary
    with pytest.raises(ValueError, match='core certification incomplete'):
        report(manifest, results, require_core=True)
    manifest.write_text(manifest.read_text().replace('b' * 64, 'c' * 64))
    with pytest.raises(ValueError, match='candidate'):
        report(manifest, results)


def test_sdk_changes_select_v2_offline_boundaries():
    scope = select(['packages/policy-sdk/src/rc_policy_sdk/session.py'])
    assert scope['sdk'] and scope['policies'] == ['example', 'hold']
    assert {'tests/test_policy_v2_offline.py', 'tests/test_policy_v2_review.py'} <= set(scope['core'])
    connector = select(['packages/connector-sdk/src/rc_connector_sdk/client.py'])
    assert 'tests/test_connector_client.py' in connector['core']
    assert not connector['policies'] and not connector['sdk']


def test_source_changes_route_to_existing_specialists_and_browser_specs():
    for path, target in (
        ('src/robot_control/buffer.py', 'connector_buffer'),
        ('src/robot_control/controller.py', 'control_edges'),
        ('src/robot_control/controller.py', 'connector_rejection'),
        ('src/robot_control/controller.py', 'observation_freshness'),
        ('src/robot_control/connector.py', 'observation_freshness'),
        ('src/robot_control/connector_control.py', 'connector_rejection'),
        ('src/robot_control/connector_control.py', 'example_simulation'),
        ('src/robot_control/connector_lifecycle.py', 'connector_switch'),
        ('src/robot_control/scheduling.py', 'periodic_hold'),
        ('src/robot_control/recording_images.py', 'recording_image_refs'),
        ('src/robot_control/chain_process.py', 'native_chain_process'),
        ('src/robot_control/external.py', 'external_resources'),
        ('src/robot_control/operations.py', 'tui_batches'),
        ('src/robot_control/operations.py', 'control_edges'),
        ('src/robot_control/terminal_batches.py', 'control_edges'),
        ('src/robot_control/preview.py', 'live_preview'),
        ('src/robot_control/safety.py', 'connector_safety_runtime'),
        ('src/robot_control/policy_configuration.py', 'configure_protocol'),
        ('tests/conftest.py', 'example_worker'),
        ('tests/host_helpers.py', 'host_transport'),
        ('tests/chain_worker_helpers.py', 'native_chain_process'),
        ('tests/mcp_helpers.py', 'mcp_local'),
        ('tests/recording_worker_helpers.py', 'result_readiness'),
        ('tests/tui_helpers.py', 'table_tui'),
        ('connector/acone/main.py', 'connector_acone_split'),
        ('connector/mujoco/adapter.py', 'connector_mujoco'),
        ('scripts/mujoco_native.py', 'connector_mujoco'),
        ('scripts/verify_simulation.py', 'simulation_session'),
        ('packages/simulation-common/src/rc_sim/bridge.py', 'simulation_images'),
        ('packages/simulation-common/src/rc_sim/driver.py', 'example_simulation'),
        ('tests/mujoco_engine_cases.py', 'connector_mujoco'),
    ):
        paths = select([path])['core']
        assert f'tests/test_{target}.py' in paths, path
        assert all((ROOT / file).is_file() for file in paths)
    assert select(['src/robot_control/recording_media.py'])['core'] == ['tests/test_recording_media.py']
    assert select(['policy/a2_optimized/tests/model_fixtures.py'])['policies'] == ['a2_optimized']
    assert browser_specs(['webui/src/lib/shared-feed.ts', 'webui/tests/e2e/poses.spec.ts']) == [
        'tests/e2e/monitor.spec.ts', 'tests/e2e/poses.spec.ts']
    assert browser_specs(['webui/src/components/RuntimeOverview.vue', 'webui/src/lib/pose/comparison.ts']) == [
        'tests/e2e/poses.spec.ts', 'tests/e2e/workspace.spec.ts']
    assert not browser_specs(['docs/webui.md', 'webui/tests/e2e/removed.spec.ts'])
