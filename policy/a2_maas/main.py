"""SDK callbacks for the A2 MaaS CPU policy."""
from rc_a2_maas.configuration import configure, validate_config
from rc_a2_maas.runtime import RemotePolicy


def initialize(config, *, runtime):
    return RemotePolicy(config)


def policy(context, state, action_chunk, images, config, *, runtime):
    return context.step(state, action_chunk, images, runtime)


def observe(context, state, images, config, *, runtime):
    context.observe(images, runtime)


def monitor(context):
    return context.monitor()


def resume_context(context):
    context.resume()


def reset_context(context):
    context.reset()


def switch_task(context, task):
    if not isinstance(task, str) or not task.strip():
        raise ValueError('task must be nonempty')
    return {'params.task': task}


def release(context):
    if context is not None:
        context.close()
