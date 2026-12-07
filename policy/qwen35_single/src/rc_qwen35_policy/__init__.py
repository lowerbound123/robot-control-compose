"""Installable qwen35_single Policy v2 interface; configuration imports stay lightweight."""
__all__ = ['Qwen35Policy']


def __getattr__(name):
    if name != 'Qwen35Policy':
        raise AttributeError(name)
    from .policy import Qwen35Policy
    globals()[name] = Qwen35Policy
    return Qwen35Policy
