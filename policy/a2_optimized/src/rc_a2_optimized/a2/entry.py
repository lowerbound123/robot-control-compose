"""Pure configuration helpers for the A2 public class."""
from functools import partial

from ..configuration import load_model_config, validate_manifest
from ..settings import configure_policy

HOT_MODEL_KEYS = ('model_config.execution.pipelined', 'model_config.transition.trunk_mode')


def load_a2_config(path, **kwargs):
    return load_model_config(path, trunk_modes=('close', 'tail'), **kwargs)



def configure_a2(context, config, key, value, callback, root, robot_type):
    return configure_policy(context, config, key, value, callback, root,
                            load_config=partial(load_a2_config, robot_type=robot_type), hot_model_keys=HOT_MODEL_KEYS)
