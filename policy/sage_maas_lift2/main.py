from pathlib import Path

from rc_sage_maas_lift2.configuration import configure, switch_model, validate_config
from rc_sage_maas_lift2.entry import SagePolicy, monitor, observe, resume_context, switch_task, wants_observations


def initialize(config, *, runtime):
    return SagePolicy(config, Path(__file__).resolve().parent, 'arx_lift2')


def policy(context, state, action_chunk, images, config, *, runtime):
    return context.step(state, action_chunk, images, runtime)


def reset_context(context):
    context.reset()


def release(context):
    if context is not None:
        context.backend.close()
