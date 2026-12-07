#!/usr/bin/env python3
"""Inspect the durable prefix of an RC recording without modifying it."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from robot_control.recording_schema import verify_recording


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('session', type=Path)
    args = parser.parse_args()
    try:
        result = verify_recording(args.session)
    except (ValueError, OSError, KeyError) as exc:
        parser.exit(1, f'{exc}\n')
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(bool(result['unsealed_references']))


if __name__ == '__main__':
    raise SystemExit(main())
