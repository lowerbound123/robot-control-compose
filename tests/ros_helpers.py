"""Simulator shutdown and controller checks for ROS integration."""
import os
import signal
import subprocess
import time

import pytest


def until(predicate, controller, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        if controller.status()["state"] == "fault":
            pytest.fail(f"RC fault: {controller.status()}\n{list(controller.events.queue)}")
        time.sleep(.01)
    pytest.fail(f"ROS RC condition timed out: {controller.status()}\n{list(controller.events.queue)}")


def _stop_simulator(process):
    if process.poll() is None:
        os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=2)
