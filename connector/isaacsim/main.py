"""ACOne isaacsim source for rc_connector_sdk."""

from rc_sim.driver import SimulationRobot


def create_connector(config):
    return SimulationRobot(config, __file__)
