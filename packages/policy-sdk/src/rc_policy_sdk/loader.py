"""Class-only loader, usable without a worker or POSIX transport."""
import importlib.util
import inspect
from pathlib import Path
import sys
import types
from uuid import uuid4
from .policy import BasePolicy, PolicyCapabilities


_SIGNATURES = {
    'initialize': ((None,), {'services': None}),
    'step': ((None, None, None), {'call': None}),
    'reset': ((), {}), 'resume': ((), {}), 'close': ((), {}),
    'validate_config': ((None,), {'policy_root': None}),
    'wants_observations': ((), {}),
    'observe': ((None, None), {'call': None}), 'monitor': ((), {}),
    'configure': ((None, None, None, None), {}), 'export_config': ((None,), {}),
}


def validate_policy_class(cls, *, require_no_args=True):
    if not inspect.isclass(cls) or not issubclass(cls, BasePolicy) or inspect.isabstract(cls):
        raise TypeError('Policy must be a concrete BasePolicy class; function API is unsupported')
    if type(cls.API_VERSION) is not int or cls.API_VERSION != 2:
        raise ValueError('Policy must declare API_VERSION = 2')
    if not isinstance(cls.capabilities, PolicyCapabilities):
        raise TypeError('Policy.capabilities must be PolicyCapabilities')
    if require_no_args:
        try:
            inspect.signature(cls).bind()
        except TypeError as exc:
            raise TypeError('production Policy must support construction without arguments') from exc
    enabled = {name for name, value in vars(cls.capabilities).items() if value}
    for name, (args, kwargs) in _SIGNATURES.items():
        function = getattr(cls, name, None)
        optional = name in vars(cls.capabilities)
        if optional and name not in enabled:
            continue
        if optional and name != 'resume' and function is getattr(BasePolicy, name):
            raise TypeError('declared capability has no implementation: ' + name)
        if (not inspect.isfunction(function) or inspect.iscoroutinefunction(function)
                or inspect.isgeneratorfunction(function) or inspect.isasyncgenfunction(function)
                or isinstance(inspect.getattr_static(cls, name), (staticmethod, classmethod))):
            raise TypeError('policy hook must be a synchronous instance method: ' + name)
        try:
            inspect.signature(function).bind(None, *args, **kwargs)
        except TypeError as exc:
            raise TypeError('invalid policy hook signature: ' + name) from exc
    return cls


def load_policy_class(directory, namespace=None):
    directory = Path(directory).resolve()
    path = directory / 'main.py'
    namespace = namespace or '_rc_policy_' + uuid4().hex
    package = types.ModuleType(namespace)
    package.__path__ = [str(directory)]
    package.__package__ = namespace
    sys.modules[namespace] = package
    spec = importlib.util.spec_from_file_location(namespace + '.main', path)
    if spec is None or spec.loader is None:
        raise ImportError('cannot load policy entry: ' + str(path))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
        if any(name in vars(module) for name in ('initialize', 'policy', 'reset_context', 'release')):
            raise TypeError('legacy function Policy entry is unsupported; export Policy class')
        return validate_policy_class(getattr(module, 'Policy', None))
    except BaseException:
        sys.modules.pop(spec.name, None)
        sys.modules.pop(namespace, None)
        raise
