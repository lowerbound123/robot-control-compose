"""The v2 online image facade keeps the POSIX borrow and release proof intact."""
from types import SimpleNamespace

import numpy as np
import pytest

from rc_policy_sdk.host_services import HostPolicyServices, mapped_policy_images
from rc_policy_sdk.image_data import PolicyImages
from rc_policy_sdk.images import ImagePool


def test_online_image_facade_is_readonly_zero_copy_and_descriptor_service_is_bound(tmp_path):
    pool = ImagePool(cameras=('head',))
    pool.publish('head', np.ones((2, 3, 3), dtype=np.uint8), 12.5)
    lease = pool.acquire()
    channel = SimpleNamespace(context_id='c', config_version=1,
                              rpc=lambda method, **payload: (method, payload))
    services = HostPolicyServices(channel, source_id='example', instance_id='example-0', policy_root=tmp_path)
    try:
        with mapped_policy_images(lease.descriptors, 'c') as images:
            assert isinstance(images, PolicyImages)
            assert not images['head'].flags.writeable
            assert images['head'].sum() == 18
            info = images.metadata['head']
            assert (info.timestamp, info.shape, info.dtype) == (12.5, (2, 3, 3), 'uint8')
            descriptors = services.image_leases.descriptors(images)
            assert descriptors == lease.descriptors
            descriptors['head']['shape'][0] = 99
            assert services.image_leases.descriptors(images) == lease.descriptors
            assert services.image_leases.retain_remote('r', 'q', lease.descriptors)[1]['context_id'] == 'c'
        assert len(images) == 0
        services.close()
        with pytest.raises(RuntimeError, match='context'):
            services.image_leases.release_images('r', 'q')
    finally:
        lease.release()
        pool.close()


def test_retained_array_still_prevents_shared_mapping_release():
    pool = ImagePool(cameras=('head',))
    pool.publish('head', np.ones((2, 3), dtype=np.uint8), 0.)
    lease = pool.acquire()
    retained = []
    try:
        with pytest.raises(BufferError, match='retained an image'):
            with mapped_policy_images(lease.descriptors, 'c') as images:
                retained.append(images['head'])
        assert len(images) == 0
        retained.clear()
    finally:
        retained.clear()
        lease.release()
        pool.close()
