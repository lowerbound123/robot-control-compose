from rc_policy_sdk import PolicyChain
from .chain_hold_steps.hold import Hold
from .chain_hold_steps.trim import Trim

class Policy(PolicyChain):
    def __init__(self):
        super().__init__([Hold, Trim])
