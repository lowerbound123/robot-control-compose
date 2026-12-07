"""CI selects only relevant checks and binds evidence to an exact candidate."""
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts' / 'release'))
from ci_scope import select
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
    assert '--level direct' in (ROOT / '.github/workflows/ci.yml').read_text()
