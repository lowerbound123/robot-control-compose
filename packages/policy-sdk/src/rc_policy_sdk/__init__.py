"""Lightweight SDK; importing identity/configuration validation never loads array libraries."""
from importlib import import_module

_EXPORTS = {'PolicyEvent':'events', 'ImageLease':'images', 'ImagePool':'images', 'map_images':'images',
            'ActionChunk':'actions', 'normalize_actions':'actions', 'PolicyChain':'chain',
            'GlobalStateConflict':'global_data', 'Table':'tables', 'TableOutput':'tables'}
_EXPORTS.update({
    'BasePolicy': 'policy', 'PolicyCapabilities': 'policy',
    'PolicyCall': 'context', 'PolicyIdentity': 'context',
    'PolicyImages': 'image_data', 'ImageMetadata': 'image_data',
    'PolicyResult': 'results', 'PauseRequest': 'results', 'FinishRequest': 'results',
    'PolicyServices': 'services', 'UnsupportedCapabilityError': 'services',
})
__all__ = list(_EXPORTS)


def __getattr__(name):
    if name not in _EXPORTS:
        raise AttributeError(name)
    value = getattr(import_module('.'+_EXPORTS[name], __name__), name)
    globals()[name] = value
    return value
