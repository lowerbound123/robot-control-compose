import time
import numpy as np
from rc_policy_sdk import BasePolicy

class Policy(BasePolicy):
    def initialize(self, config, *, services):
        super().initialize(config, services=services)
        self.calls = 0
    def step(self, state, action_chunk, images, *, call):
        params = self.policy_config['params']
        time.sleep(params['delay_s'])
        self.calls += 1
        return self.make_result(np.repeat(np.asarray(state['qpos'])[None, :], params['chunk_size'], axis=0))
    def reset(self):
        self.calls = 0
