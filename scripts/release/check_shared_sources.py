"""Check explicitly shared copies without importing any policy or vendor code."""
import argparse
import hashlib
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2] / 'policy'
# The first directory is the maintenance source. Deployment remains self-contained.
GROUPS = (
    (('internvla_maas/src/rc_internvla_maas', 'sage_maas/src/rc_sage_maas/transport',
      'sage_maas_lift2/src/rc_sage_maas_lift2/transport'),
     ('backend.py', 'codec.py', 'images.py', 'metrics.py')),
    (('a2_optimized/src/rc_a2_optimized', 'a2_optimized_lift2/src/rc_a2_optimized_lift2'),
     ('runtime.py', 'graphs.py', 'backend.py', 'configuration.py')),
    (('qwen35_single/src/rc_qwen35_policy', 'qwen35_twostage/src/rc_qwen35_twostage'),
     ('backend.py', 'configuration.py', 'runtime.py', 'patches.py', 'statistics.py')),
)


def check(source, root=ROOT):
    if not (root / source / 'main.py').is_file():
        raise ValueError(f'unknown policy source: {source}')
    for directories, names in GROUPS:
        if source not in {folder.split('/')[0] for folder in directories}:
            continue
        for name in names:
            original = root / directories[0] / name
            expected = original.read_bytes()
            for folder in directories[1:]:
                target = root / folder / name
                if target.read_bytes() != expected:
                    raise ValueError(f'shared implementation differs: {target} vs {original}')
    manifest = root / source / 'SOURCE_MANIFEST.json'
    if manifest.exists():
        for path, metadata in json.loads(manifest.read_text())['files'].items():
            target = manifest.parent / path
            if not target.resolve().is_relative_to(manifest.parent.resolve()):
                raise ValueError(f'nonlocal manifest entry: {path}')
            if hashlib.sha256(target.read_bytes()).hexdigest() != metadata['sha256']:
                raise ValueError(f'stale local sha256 in {manifest}: {path}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True)
    check(parser.parse_args().source)
