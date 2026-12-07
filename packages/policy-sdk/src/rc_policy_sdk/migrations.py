"""JSON protocol for source-owned, offline configuration migration callbacks."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import importlib
import json
from pathlib import Path
import sys
from typing import Mapping


@dataclass(frozen=True)
class MigrationInput:
    from_version: int
    to_version: int
    documents: Mapping[str, dict]
    expected_hashes: Mapping[str, str | None]
    templates: Mapping[str, dict] = field(default_factory=dict)


@dataclass(frozen=True)
class MigrationResult:
    config_schema_version: int
    documents: Mapping[str, dict]
    removed_paths: tuple[str, ...] = ()


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', type=Path, required=True)
    parser.add_argument('--entry', required=True)
    args = parser.parse_args()
    sys.path.insert(0, str(args.directory.resolve()))
    module, callback = args.entry.split(':')
    request = MigrationInput(**json.load(sys.stdin))
    result = getattr(importlib.import_module(module), callback)(request)
    if not isinstance(result, MigrationResult):
        raise ValueError('invalid migration result')
    json.dump(asdict(result), sys.stdout, allow_nan=False, ensure_ascii=False)


if __name__ == '__main__':
    # Use the canonical class identity in policy callbacks under python -m.
    from rc_policy_sdk.migrations import main
    main()
