"""Offline contract runner for a policy's own cases. Install the SDK test extra."""
from contextlib import nullcontext
from dataclasses import dataclass, field
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sys
from types import ModuleType
from typing import Callable, ContextManager

import numpy as np

from .bundle import load_bundle
from .runtime import invoke
from .images import ImagePool, map_images
from .worker import _load_policy


class FakePolicyRuntime:
    """Counters and event sink for a single deterministic observation."""
    observation_id = 'contract-observation'
    consumed_actions = 0
    control_epoch = 1
    config_version = 1
    defer_action_transition = False

    def __init__(self):
        self.events = []
        self.outcomes = []
        self.tables = []

    def pause(self, reason):
        self.outcomes.append(('pause', reason))

    def finish(self, reason, *, outcome='completed'):
        self.outcomes.append((outcome, reason))

    def log_table(self, table):
        self.tables.append(table)

    def emit_event(self, event):
        self.events.append(event)
        return f'contract-{len(self.events)}'


class TestImages(dict):
    """Read-only image views with the descriptor metadata available to a callback."""
    def __init__(self):
        frames = {}
        self.descriptors = {}
        for camera in ('head', 'left_wrist', 'right_wrist'):
            frame = np.zeros((8, 12, 3), dtype=np.uint8)
            frame.flags.writeable = False
            frames[camera] = frame
            self.descriptors[camera] = {'timestamp': 1., 'shape': list(frame.shape), 'dtype': 'uint8'}
        super().__init__(frames)


@dataclass
class PolicyContractCase:
    module: ModuleType
    config: dict
    expected_result: Callable
    state: dict = field(default_factory=lambda: {'qpos': list(range(14)), 'eef': [0.] * 14, 'timestamp': 1.})
    action_chunk: object = field(default_factory=list)
    images: dict = field(default_factory=TestImages)
    runtime: FakePolicyRuntime = field(default_factory=FakePolicyRuntime)
    backend: ContextManager = field(default_factory=nullcontext)
    after_release: Callable | None = None
    inject_timeout: Callable | None = None


def load_entry(directory, *, sources=()):
    """Use the worker's import semantics with only source paths owned by this bundle."""
    directory = Path(directory).resolve()
    for relative in reversed(sources):
        path = (directory / relative).resolve()
        if not path.is_dir() or not path.is_relative_to(directory):
            raise ValueError(f'invalid bundle import path: {relative}')
        sys.path.insert(0, str(path))
    return _load_policy(directory, '_rc_contract_entry')


def example_config(directory):
    from ruamel.yaml import YAML
    yaml = YAML(typ='safe')
    return yaml.load((directory / 'policy.yaml.example').read_text(encoding='utf-8'))


def run_contract(directory, tmp_path):
    directory = Path(directory).resolve()
    bundle = load_bundle(directory)
    path, function = bundle.contract_entry.split(':')
    entry = spec_from_file_location('_rc_contract_case', directory / path)
    module = module_from_spec(entry)
    sys.modules[entry.name] = module
    entry.loader.exec_module(module)
    case = getattr(module, function)(Path(tmp_path))
    if not isinstance(case, PolicyContractCase):
        raise TypeError('build_case must return PolicyContractCase')
    pool = ImagePool(cameras=tuple(case.images) or ('head',), slots=1)

    def call(context):
        with pool.acquire() as lease:
            with map_images(lease.descriptors) as images:
                return invoke(case.module.policy, (context, case.state, case.action_chunk, images, case.config),
                              case.runtime)

    try:
        for camera, frame in case.images.items():
            pool.publish(camera, frame, 1.)
        with case.backend:
            context = None
            try:
                context = invoke(case.module.initialize, (case.config,), case.runtime)
                case.expected_result(call(context))
                case.module.reset_context(context)
                if case.inject_timeout:
                    case.inject_timeout()
                    try:
                        call(context)
                    except TimeoutError:
                        pass
                    else:
                        raise AssertionError('injected backend timeout did not reach the caller')
            finally:
                case.module.release(context)
            if case.after_release is not None:
                case.after_release()
    finally:
        pool.close()


class FixedActionBackend:
    """Model substitute for AsyncChunkPolicy that repeats the observed joint positions."""
    def __init__(self, chunk_size):
        self.chunk_size = chunk_size
        self.closed = False
        self.resets = 0
        self.timed_out = False

    def load(self):
        pass

    def warmup(self):
        pass

    def reset_context(self):
        self.resets += 1

    def close(self):
        self.closed = True

    def predict(self, qpos, images, instruction):
        if self.timed_out:
            raise TimeoutError('injected backend timeout')
        return np.tile(np.asarray(qpos, dtype=np.float32), (self.chunk_size, 1))

    def inject_timeout(self):
        self.timed_out = True

    def verify_closed(self):
        if not self.closed:
            raise AssertionError('backend still open after release')


def expect_joints(rows, grippers=(6., 13.)):
    """Check the command shape and per-arm joint and gripper results."""
    def check(result):
        actions = np.asarray(getattr(result, 'actions', result))
        assert actions.shape == (rows, 14), actions.shape
        assert np.isfinite(actions).all()
        cols = [i for i in range(14) if i not in (6, 13)]
        np.testing.assert_array_equal(actions[:, cols], np.tile(cols, (rows, 1)))
        np.testing.assert_allclose(actions[:, [6, 13]], np.tile(grippers, (rows, 1)), rtol=1e-6)
    return check

def main():
    import argparse
    from importlib.metadata import version
    from packaging.specifiers import SpecifierSet

    parser = argparse.ArgumentParser(description='Run the offline callback contract in the installed SDK environment.')
    parser.add_argument('directory', type=Path)
    parser.add_argument('scratch', type=Path)
    parser.add_argument('--forbid-import-root', action='append', type=Path, default=[])
    args = parser.parse_args()
    spec = load_bundle(args.directory)
    if version('rc-policy-sdk') not in SpecifierSet(spec.sdk_requirement):
        raise ValueError(f'incompatible installed SDK, bundle requires {spec.sdk_requirement}')

    def check_paths(paths):
        for path in paths:
            if path and any(Path(path).resolve().is_relative_to(root.resolve()) for root in args.forbid_import_root):
                raise ValueError(f'callback import outside isolated bundle: {path}')

    check_paths(sys.path)
    run_contract(args.directory, args.scratch)
    check_paths(getattr(module, '__file__', None) for module in list(sys.modules.values()))


if __name__ == '__main__':
    # Use one PolicyContractCase identity when cases import this module by its package name.
    from rc_policy_sdk.testing import main as run
    run()
