from rc_policy_sdk import BasePolicy, ActionChunk

class Trim(BasePolicy):
    def validate_config(self, candidate, *, policy_root):
        limit = candidate['params']['max_steps']
        if type(limit) is not int or limit <= 0:
            raise ValueError('max_steps must be a positive integer')

    def step(self, state, action_chunk, images, *, call):
        limit = self.policy_config['params']['max_steps']
        return self.make_result(ActionChunk(action_chunk.actions[:limit], action_chunk.modes[:limit],
            None if action_chunk.clipped is None else action_chunk.clipped[:limit]))
