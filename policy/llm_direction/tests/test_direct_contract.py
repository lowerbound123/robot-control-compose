"""Source-owned class contracts, runnable with the installed SDK."""
from pathlib import Path

from rc_policy_sdk.testing_direct import DirectPolicyChecks

ROOT = Path(__file__).resolve().parents[1]


class TestDirectPolicy(DirectPolicyChecks):
    root = ROOT
