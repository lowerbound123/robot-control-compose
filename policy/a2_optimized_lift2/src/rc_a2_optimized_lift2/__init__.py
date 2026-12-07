"""Installable a2_optimized_lift2 Policy v2 interface; configuration imports stay lightweight."""
__all__ = ['A2OptimizedLift2Policy']


def __getattr__(name):
    if name != 'A2OptimizedLift2Policy':
        raise AttributeError(name)
    from .policy import A2OptimizedLift2Policy
    globals()[name] = A2OptimizedLift2Policy
    return A2OptimizedLift2Policy
