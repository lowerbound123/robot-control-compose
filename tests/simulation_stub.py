"""Loaded only in synthetic connector trees."""

import numpy as np


class Engine:
    def __init__(self, folder, spec, physics_hz, gui=False):
        self.positions = np.array(spec["home"])
        self.sim_time = 0.0
        self.dt = 1 / physics_hz
        self.cameras = spec["cameras"]

    def apply(self, commands):
        for arm, q in commands.items():
            start = 0 if arm == "left" else 8
            self.positions[start : start + 8] = q

    def sample(self):
        return self.positions, np.zeros(16), np.zeros(16)

    def diagnostics(self):
        return dict(cube=[0.38, 0.18, -0.04])

    def step(self, render):
        self.sim_time += self.dt
        return (
            {name: np.full((6, 10, 3), 100 + i, np.uint8) for i, name in enumerate(self.cameras)}
            if render
            else {}
        )

    def close(self):
        pass
