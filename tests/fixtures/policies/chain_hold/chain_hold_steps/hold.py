import numpy as np
from rc_policy_sdk import BasePolicy

class Hold(BasePolicy):
    def validate_config(self, candidate, *, policy_root):
        size = candidate['params']['chunk_size']
        if type(size) is not int or size <= 0:
            raise ValueError('chunk_size must be a positive integer')

    def step(self, state, action_chunk, images, *, call):
        size = self.policy_config['params']['chunk_size']
        mode = self.policy_config['execution']['control_mode']
        if mode == 'mixed':
            modes = ['qpos' if i % 2 == 0 else 'epos' for i in range(size)]
            return self.make_result({'actions': [state['qpos' if m == 'qpos' else 'eef'] for m in modes], 'modes': modes})
        pose = np.asarray(state['qpos' if mode == 'qpos' else 'eef']).reshape(14)
        return self.make_result(np.repeat(pose[None, :], size, axis=0))
