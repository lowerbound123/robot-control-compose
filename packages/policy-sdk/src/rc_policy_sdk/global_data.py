"""Pure versioned JSON validation and global state binding."""
from collections.abc import MutableMapping
import json
import math
import re

MAX_BYTES = 3 * 1024 * 1024

class GlobalStateConflict(RuntimeError):
    pass


def validate_key(key):
    if type(key) is not str or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', key):
        raise ValueError('global key must match [A-Za-z_][A-Za-z0-9_]*')
    return key


def _json_value(value):
    if value is None or type(value) in (str, bool, int):
        return
    if type(value) is float and math.isfinite(value):
        return
    if type(value) is list:
        for item in value:
            _json_value(item)
        return
    if type(value) is dict and all(type(key) is str for key in value):
        for item in value.values():
            _json_value(item)
        return
    raise TypeError('global values must contain only finite built-in JSON types')


def validate_values(values):
    if type(values) is not dict:
        raise TypeError('global values must be a dict')
    for key, value in values.items():
        validate_key(key)
        _json_value(value)
    return values


def encode(values, capacity=MAX_BYTES):
    validate_values(values)
    raw = json.dumps(values, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8')
    if len(raw) > capacity:
        raise ValueError('global state capacity exceeded')
    return raw


def _pairs(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError('duplicate JSON key')
        value[key] = item
    return value


def decode(raw):
    def invalid(_):
        raise ValueError('nonfinite JSON')
    return json.loads(raw, object_pairs_hook=_pairs, parse_constant=invalid)


class GlobalStateProxy(MutableMapping):
    def __init__(self, snapshot, patch, check=lambda: None):
        self._snapshot, self._patch, self._check = snapshot, patch, check

    def snapshot(self):
        self._check()
        return self._snapshot()

    def __getitem__(self, key):
        validate_key(key)
        return self.snapshot()[1][key]

    def __iter__(self):
        return iter(self.snapshot()[1])

    def __len__(self):
        return len(self.snapshot()[1])

    def __setitem__(self, key, value):
        self.patch({key: value})

    def __delitem__(self, key):
        self.patch({}, delete=(key,))

    def update(self, values=(), **kwargs):
        self.patch(dict(values, **kwargs))

    def patch(self, values, delete=(), expected_version=None):
        self._check()
        raw = encode(values)
        if isinstance(delete, str):
            raise TypeError('delete must be a sequence of keys')
        deleted = list(delete)
        for key in deleted:
            validate_key(key)
        if len(set(deleted)) != len(deleted) or set(deleted) & values.keys():
            raise ValueError('duplicate or conflicting global patch keys')
        if expected_version is not None and (type(expected_version) is not int or expected_version < 1):
            raise ValueError('expected_version must be a positive integer')
        return self._patch(decode(raw), deleted, expected_version)
