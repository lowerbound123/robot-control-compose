#!/usr/bin/env python3
"""Rename private gripper settings offline, preserving values and backing up writes."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from robot_control.yaml_config import load_yaml_config, render_yaml_config, strict_equal
from config_files import write_updates
import copy
import re

SOURCES = ('a2_optimized', 'a2_optimized_lift2', 'qwen35_history', 'qwen35_history_lift2', 'pi05', 'pi05_lift2')
GRIPPER_PARAM_RENAMES = {
    'gripper_threshold': 'gripper_upper_threshold',
    'gripper_high_value': 'gripper_upper_value',
    'gripper_low_threshold': 'gripper_lower_threshold',
    'gripper_low_value': 'gripper_lower_value',
}


def migrate_config(config):
    """Rename known field names and hints without rewriting arbitrary user values."""

    def rename_keys(values, names, location):
        renamed = {}
        for key, value in values.items():
            new = names.get(key, key)
            if new in renamed and not strict_equal(renamed[new], value):
                raise ValueError(f'{location}.{new}: conflicting old and new settings; resolve before migration')
            renamed[new] = value
        return renamed

    help_names = re.compile(r'\b(' + '|'.join(GRIPPER_PARAM_RENAMES) + r')\b')

    def rename_help(settings):
        if isinstance(settings, dict) and isinstance(settings.get('help'), str):
            settings['help'] = help_names.sub(lambda match: GRIPPER_PARAM_RENAMES[match[0]], settings['help'])

    result = copy.deepcopy(config)
    if 'params' in result:
        if not isinstance(result['params'], dict):
            raise ValueError('params must be an object')
        result['params'] = rename_keys(result['params'], GRIPPER_PARAM_RENAMES, 'params')
    names = {'params.' + old: 'params.' + new for old, new in GRIPPER_PARAM_RENAMES.items()}
    if isinstance(result.get('hot_reloadable'), list):
        paths = []
        for path in result['hot_reloadable']:
            new = names.get(path, path)
            if new not in names.values() or new not in paths:
                paths.append(new)
        result['hot_reloadable'] = paths
    hints = result.get('config_hints')
    if isinstance(hints, dict):
        rename_help(hints)
        if isinstance(hints.get('settings'), dict):
            for settings in hints['settings'].values():
                rename_help(settings)
            hints['settings'] = rename_keys(hints['settings'], names, 'config_hints.settings')
    return result





def prepare_updates(root):
    root = Path(root).resolve()
    changes = []
    for source in SOURCES:
        path = root / 'policy' / source / 'policy.yaml'
        if (path.is_symlink() or any(parent.is_symlink() for parent in path.parents
                                     if parent.is_relative_to(root))):
            raise ValueError(f'{path.relative_to(root)}: symlink configuration is not supported')
        if not path.exists():
            continue
        current = load_yaml_config(path)
        try:
            migrated = migrate_config(current)
        except ValueError as exc:
            raise ValueError(f'{path.relative_to(root)}: {exc}') from None
        if not strict_equal(current, migrated):
            changes.append((path, render_yaml_config(path, migrated)))
    return changes


def main(argv=None, *, root=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true', help='back up and write changes (default: dry run)')
    args = parser.parse_args(argv)
    root = Path(root or ROOT).resolve()
    try:
        changes = prepare_updates(root)
        if args.apply:
            write_updates(root, changes)
    except (ValueError, OSError) as exc:
        print(f'Gripper configuration migration failed: {exc}', file=sys.stderr)
        return 1
    for path, _ in changes:
        print(f'{"Migrated" if args.apply else "Would migrate"}: {path.relative_to(root)}')
    if not changes:
        print('No gripper parameter names need migration.')
    elif args.apply:
        print('Original files backed up under .setup/backups/. Reload policy instances to use the new code.')
    else:
        print('Dry run: no files changed. Use --apply to back up and write these changes.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
