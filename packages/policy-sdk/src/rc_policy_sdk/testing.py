"""Direct class contracts using ordinary NumPy data and injected backends."""
from contextlib import nullcontext
from dataclasses import dataclass, field
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sys
from typing import Callable, ContextManager
import numpy as np
from .bundle import load_bundle
from .image_data import PolicyImages
from .loader import load_policy_class
from .offline import OfflinePolicySession


class TestImages(PolicyImages):
    __test__ = False

    def __init__(self):
        cameras = ('head', 'left_wrist', 'right_wrist')
        images = PolicyImages.from_arrays({camera: np.zeros((8, 12, 3), dtype=np.uint8)
                                           for camera in cameras},
                                          timestamps={camera: 1. for camera in cameras})
        super().__init__(images._frames, images.metadata)


@dataclass
class PolicyContractCase:
    factory: Callable
    config: dict
    expected_result: Callable
    state: dict = field(default_factory=lambda: {'qpos': list(range(14)), 'eef': [0.] * 14, 'timestamp': 1.})
    action_chunk: object = field(default_factory=list)
    images: PolicyImages = field(default_factory=TestImages)
    backend: ContextManager = field(default_factory=nullcontext)
    after_release: Callable | None = None
    inject_timeout: Callable | None = None
    policy_root: Path | None = None


def load_entry(directory, *, sources=()):
    directory = Path(directory).resolve()
    for relative in reversed(sources):
        path = (directory / relative).resolve()
        if not path.is_dir() or not path.is_relative_to(directory):
            raise ValueError(f'invalid bundle import path: {relative}')
        sys.path.insert(0, str(path))
    return load_policy_class(directory)


def example_config(directory):
    from ruamel.yaml import YAML
    return YAML(typ='safe').load((Path(directory) / 'policy.yaml.example').read_text(encoding='utf-8'))


def load_case(directory, tmp_path):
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
    return bundle, case


def run_contract(directory, tmp_path):
    bundle, case = load_case(directory, tmp_path)
    with case.backend:
        with OfflinePolicySession(case.factory, config=case.config, source_id=bundle.source_id,
                                  policy_root=case.policy_root or directory) as session:
            def call():
                return session.step(case.state, case.action_chunk, case.images,
                    observation_id='contract-observation', consumed_actions=0, control_epoch=1)
            case.expected_result(call())
            session.reset()
            session.resume()
            if case.inject_timeout:
                case.inject_timeout()
                try:
                    call()
                except TimeoutError:
                    pass
                else:
                    raise AssertionError('injected backend timeout did not reach the caller')
        if case.after_release is not None:
            case.after_release()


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
        actions = result.chunk.actions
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

    parser = argparse.ArgumentParser(description='Run the direct class contract in the installed SDK environment.')
    parser.add_argument('--mode', choices=('direct', 'ipc'), default='direct')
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
                raise ValueError(f'policy import outside isolated bundle: {path}')

    check_paths(sys.path)
    if args.mode == 'ipc':
        from .testing_ipc import run_contract as check
    else:
        check = run_contract
    check(args.directory, args.scratch)
    check_paths(getattr(module, '__file__', None) for module in list(sys.modules.values()))


if __name__ == '__main__':
    # Use one PolicyContractCase identity when cases import this module by its package name.
    from rc_policy_sdk.testing import main as run
    run()
