from pathlib import Path
import sys

TESTS = Path(__file__).resolve().parent
sys.path[:0] = [str(TESTS), str(TESTS.parent / 'src')]


import pytest


@pytest.fixture
def isolated_vendor(monkeypatch):
    monkeypatch.syspath_prepend(str(TESTS.parent / 'vendor'))
