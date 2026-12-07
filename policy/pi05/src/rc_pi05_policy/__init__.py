"""Installable pi05 Policy v2 interface; configuration imports stay lightweight."""
__all__ = ['Pi05Policy']


def __getattr__(name):
    if name != 'Pi05Policy':
        raise AttributeError(name)
    from .policy import Pi05Policy
    globals()[name] = Pi05Policy
    return Pi05Policy
