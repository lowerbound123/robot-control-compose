"""Installable pi05_lift2 Policy v2 interface; configuration imports stay lightweight."""
__all__ = ['Pi05Lift2Policy']


def __getattr__(name):
    if name != 'Pi05Lift2Policy':
        raise AttributeError(name)
    from .policy import Pi05Lift2Policy
    globals()[name] = Pi05Lift2Policy
    return Pi05Lift2Policy
