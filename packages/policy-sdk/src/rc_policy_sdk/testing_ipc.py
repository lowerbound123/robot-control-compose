"""Explicit POSIX borrowing contract; install the SDK host extra to run it."""
from pathlib import Path
from .testing import load_case
from .context import PolicyCall
from .host_services import mapped_policy_images
from .images import ImagePool
from .offline import LocalPolicyServices
from .session import PolicySession


def run_contract(directory, tmp_path):
    bundle, case = load_case(directory, tmp_path)
    pool = ImagePool(cameras=tuple(case.images) or ('head',), slots=1)
    binding = LocalPolicyServices(source_id=bundle.source_id, instance_id=case.config['id'],
                                  policy_root=case.policy_root or Path(directory))
    session = PolicySession(case.factory, case.config, services=binding)
    try:
        for camera, frame in case.images.items():
            pool.publish(camera, frame, case.images.metadata[camera].timestamp)
        with case.backend:
            try:
                session.initialize()
                def call():
                    with pool.acquire() as lease:
                        with mapped_policy_images(lease.descriptors, binding.identity.context_id) as images:
                            return session.step(case.state, case.action_chunk, images,
                                call=PolicyCall('ipc-contract', 0, 1, 1, binding.identity.context_id))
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
                        raise AssertionError('backend timeout did not reach the caller')
            finally:
                session.close()
            if case.after_release:
                case.after_release()
    finally:
        pool.close()
