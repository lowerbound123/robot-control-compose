"""Installable a2_optimized Policy v2 interface; configuration imports stay lightweight."""
__all__ = ['A2OptimizedPolicy']


def __getattr__(name):
    if name != 'A2OptimizedPolicy':
        raise AttributeError(name)
    from .policy import A2OptimizedPolicy
    globals()[name] = A2OptimizedPolicy
    return A2OptimizedPolicy
