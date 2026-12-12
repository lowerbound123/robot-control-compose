"""A2 history and cache hit diagnostics on each retained public policy."""
import numpy as np
import pytest

from source_helpers import policy_case

from fixtures.history_test_backend import Model
from history_helpers import ROOT, model_file
from rc_policy_sdk import PolicyCall
from rc_policy_sdk.offline import LocalPolicyServices
from rc_policy_sdk.performance import Trace
from rc_policy_sdk.testing import TestImages, example_config, load_entry


@pytest.fixture(params=[policy_case('a2_optimized'), policy_case('a2_optimized_lift2')], ids=['a2_acone', 'a2_lift2'])
def history_policy(request, tmp_path):
    source = request.param
    folder = ROOT / 'policy' / source
    policy_class = load_entry(folder, sources=('src',))
    manifest = example_config(folder)
    path = model_file(tmp_path, x=50, robot_type=policy_class.robot_type)
    manifest['params']['model_config_path'] = str(path)
    backend = Model(tmp_path)
    policy = policy_class(backend=backend)
    services = LocalPolicyServices(source_id=source, instance_id=source, policy_root=tmp_path)
    try:
        policy.initialize(manifest, services=services)
        yield policy, backend
    finally:
        policy.close()
        services.close()


def test_cached_history_reports_lock_history_and_cache_without_model_call(history_policy):
    policy, backend = history_policy
    trace = Trace.start('run:cached:29')
    call = PolicyCall('cached', 0, 1, 1, policy.services.identity.context_id, performance=trace)
    old = np.ones((29, 14), np.float32)
    result = policy.step({'qpos': [0.] * 14}, old, TestImages(), call=call)
    np.testing.assert_array_equal(result.chunk.actions, old)
    assert backend.calls == 0
    points = {p['stage']: p for p in trace.data['points']}
    assert {'history.lock_acquired', 'history.update', 'history.snapshot', 'history.cache'} <= points.keys()
    assert points['history.cache']['remaining_actions'] == 29
    assert 'history.model' not in points
    assert points['history.lock_acquired']['wait_ns'] >= 0


def test_resume_preserves_observed_history_and_reset_clears_it(history_policy):
    policy, _ = history_policy
    images = TestImages()
    for count in (0, 16):
        call = PolicyCall(str(count), count, 1, 1, policy.services.identity.context_id)
        policy.observe({'qpos': [0.] * 14}, images, call=call)
    frames = tuple(policy.history.frames)
    assert frames
    policy.resume()
    assert tuple(policy.history.frames) == frames and policy.history.tick == 16
    policy.reset()
    assert not policy.history.frames and policy.history.tick == 0
