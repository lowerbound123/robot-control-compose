"""Installable qwen35_twostage Policy v2 interface; configuration imports stay lightweight."""
__all__ = ['Qwen35TwoStagePolicy']


def __getattr__(name):
    if name != 'Qwen35TwoStagePolicy':
        raise AttributeError(name)
    from .policy import Qwen35TwoStagePolicy
    globals()[name] = Qwen35TwoStagePolicy
    return Qwen35TwoStagePolicy
