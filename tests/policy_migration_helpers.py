"""Exercise source-owned migration callbacks on temporary legacy configuration sets."""
from dataclasses import asdict
import importlib.util
from pathlib import Path
import shutil
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from config_files import configuration_updates


def migration_updates(root):
    for directory in (root / 'policy').iterdir():
        source = Path(__file__).resolve().parents[1] / 'policy' / directory.name
        if not (source / 'policy_migrations.py').exists() or (directory / 'bundle.json').exists():
            continue
        for relative in ('main.py', 'tests/contract_case.py', 'policy_migrations.py', 'bundle.json'):
            destination = directory / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source / relative, destination)

    def run(directory, bundle, request):
        spec = importlib.util.spec_from_file_location('test_owned_migration', directory / 'policy_migrations.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return asdict(module.migrate_config(request))
    return configuration_updates(root, migration_runner=run)
