"""The bundle's model code is reproducible from its declared public release or project source."""
import hashlib
import json
from pathlib import Path


def test_source_inventory_covers_entire_runtime_and_exact_bytes():
    root = Path(__file__).resolve().parents[1]
    vendor = root / 'vendor'
    manifest = json.loads((vendor / 'SOURCE_MANIFEST.json').read_text())
    assert manifest['source_repository'] == 'https://github.com/Sage-PhysicalAI/SageVLA-A-series'
    assert manifest['source_commit'] == '3a6b7a46aa479dd0b6a3af6a59ada366b3e34dd8'
    assert 'CC BY-NC-SA 4.0' in (vendor / 'LICENSE').read_text()
    paths = {p.relative_to(vendor).as_posix() for p in (vendor / 'lerobot').rglob('*')
             if p.suffix in ('.py', '.yaml')}
    assert paths == set(manifest['files'])
    for path, item in manifest['files'].items():
        assert hashlib.sha256((vendor / path).read_bytes()).hexdigest() == item['sha256'], path
