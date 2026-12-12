"""Chain manifests and synthetic member directories."""
import json


def add_policy(root, identity, *, mode="qpos", commands=None):
    folder = root / identity
    folder.mkdir()
    config = {"schema_version": 3, "id": identity,
              "execution": {"mode": "async", "call_every_actions": 3, "control_mode": mode},
              "params": {"value": 1}, "hot_reloadable": ["params.value"], "tui_commands": commands or {}}
    (folder / "policy.yaml").write_text(json.dumps(config))
    (folder / "main.py").write_text("def initialize(config): pass\ndef policy(*args): pass\ndef reset_context(context): pass\ndef release(context): pass\n")
    (folder / "main.py").with_name("compose.yaml").write_text("services:\n  policy:\n    image: fixture:local\n")
    return config


def add_chain(root, identities):
    folder = root / "default_chain"
    folder.mkdir(exist_ok=True)
    config = {"schema_version": 3, "id": "default_chain", "kind": "chain", "policies": identities}
    (folder / "policy.yaml").write_text(json.dumps(config))
    return config
