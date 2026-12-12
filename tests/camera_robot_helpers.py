"""Three-camera controller double shared by model integration tests."""
import time

from connector_helpers import MockRobot
from worker_helpers import wait


class ThreeCameraRobot(MockRobot):
    def read_images(self):
        import numpy as np
        return {name: (np.full((8, 8, 3), i, np.uint8), time.monotonic())
                for i, name in enumerate(('head', 'left_wrist', 'right_wrist'), 1)}


def completed(controller, command):
    identity = controller.submit(command)
    def poll():
        receipt = controller.get_operation(identity)
        return receipt if receipt and receipt['status'] in ('succeeded', 'failed', 'cancelled') else None
    return wait(poll)
