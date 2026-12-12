import os
from pathlib import Path
import sys

import pytest

from controller_helpers import setup_controller as setup_controller
from example_helpers import example_mcp as example_mcp, example_rc as example_rc


# Project-level acceptance may compare policies in one interpreter; each business
# namespace still resolves to its own policy directory, never a shared package.
ROOT = Path(__file__).resolve().parents[1]
selection = os.environ.get('RC_TEST_POLICY_SOURCES')
POLICY_SOURCES = ([str(path) for path in sorted((ROOT/'policy').glob('*/src'))]
                  if selection is None else [p for p in selection.split(os.pathsep) if p])
sys.path[:0] = POLICY_SOURCES
os.environ['PYTHONPATH'] = os.pathsep.join([*POLICY_SOURCES, os.environ.get('PYTHONPATH','')])


@pytest.fixture(autouse=True)
def close_test_hosts():
    yield
    # A parser-only test must not load the host, IPC or model environment.
    helpers = sys.modules.get('host_helpers')
    if helpers is not None:
        helpers.cleanup_hosts()


def pytest_collection_modifyitems(config, items):
    selection = os.environ.get('RC_TEST_POLICY_FILTER')
    if not selection:
        return
    selected = set(selection.split(','))
    keep, excluded = [], []
    for item in items:
        mark = item.get_closest_marker('policy_source')
        (excluded if mark and mark.args[0] not in selected else keep).append(item)
    if excluded:
        items[:] = keep
        config.hook.pytest_deselected(items=excluded)
