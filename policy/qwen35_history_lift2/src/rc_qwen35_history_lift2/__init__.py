"""Installable qwen35_history_lift2 Policy v2 interface; configuration imports stay lightweight."""
__all__ = ['Qwen35HistoryLift2Policy']


def __getattr__(name):
    if name != 'Qwen35HistoryLift2Policy':
        raise AttributeError(name)
    from .policy import Qwen35HistoryLift2Policy
    globals()[name] = Qwen35HistoryLift2Policy
    return Qwen35HistoryLift2Policy
