"""Source-owned class contracts, runnable with the installed SDK."""
from pathlib import Path

from rc_policy_sdk.testing_direct import DirectPolicyChecks

ROOT = Path(__file__).resolve().parents[1]


class TestDirectPolicy(DirectPolicyChecks):
    root = ROOT


def test_transport_partial_load_closes_unstarted_loop(tmp_path, monkeypatch):
    import importlib
    import pytest
    from rc_policy_sdk.testing import load_case
    load_case(ROOT, tmp_path)  # Establish the same bundle-owned import path as the contract fixture.
    module = importlib.import_module('rc_sage_maas_lift2.transport.backend')
    backend = module.MaasBackend({'service': {'api_key': 'fixture', 'close_timeout_s': .1, 'connect_timeout_s': 1.}})
    def fail_start(self):
        raise RuntimeError('injected thread start failure')
    monkeypatch.setattr(module.threading.Thread, 'start', fail_start)
    try:
        with pytest.raises(RuntimeError, match='injected thread start failure'):
            backend.load()
    finally:
        backend.close()
    assert backend._loop.is_closed()
