"""Lightweight SDK; importing identity/configuration validation never loads array libraries."""
from importlib import import_module

_EXPORTS = {'PolicyEvent':'events', 'ImageLease':'images', 'ImagePool':'images', 'map_images':'images',
            'ActionChunk':'actions', 'normalize_actions':'actions', 'PolicyChain':'chain',
            'GlobalStateConflict':'global_state', 'Table':'tables', 'TableOutput':'tables'}
__all__ = list(_EXPORTS)


def __getattr__(name):
    if name not in _EXPORTS:
        raise AttributeError(name)
    value = getattr(import_module('.'+_EXPORTS[name], __name__), name)
    globals()[name] = value
    return value
