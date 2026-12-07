"""Installable qwen35_history Policy v2 interface; configuration imports stay lightweight."""
__all__ = ['Qwen35HistoryPolicy']


def __getattr__(name):
    if name != 'Qwen35HistoryPolicy':
        raise AttributeError(name)
    from .policy import Qwen35HistoryPolicy
    globals()[name] = Qwen35HistoryPolicy
    return Qwen35HistoryPolicy
