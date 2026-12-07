"""Configuration and typed arguments for local policy commands (no UI imports)."""
import inspect
import math
import re
import shlex

from rc_policy_sdk.command_syntax import ROOT_COMMANDS, POLICY_COMMAND_RESERVED
from rc_policy_sdk.argument_hints import executable_type, normalize_parameter
from rc_policy_sdk.help_metadata import help_string, normalize_help_details

BUILTIN_COMMANDS = ROOT_COMMANDS
RELOAD_EFFECTS = ("reload_policy", "reload_all_policy", "reinitialize_policy")
COMMAND_EFFECTS = (*RELOAD_EFFECTS, "update_config")
_TYPES = {"str": "", "int": 0, "float": 0., "bool": False}
_CORE_METHODS = frozenset({
    "initialize", "step", "reset", "resume", "close", "validate_config",
    "wants_observations", "observe", "monitor", "configure", "export_config", "make_result",
})


def check_command_effects(specs, peer):
    supported = peer.get("tui_command_effects_v2", [])
    for spec in specs.values():
        effect = spec.get("effect")
        if effect and (not isinstance(supported, list) or effect not in supported):
            raise ValueError(f"missing v2 {effect} capability; upgrade RC and rc-policy-sdk")


def command_specs(config):
    workers = config.get("execution", {}).get("tui_command_workers", 4)
    if type(workers) is not int or workers <= 0:
        raise ValueError("execution.tui_command_workers must be a positive integer")
    raw = config.get("tui_commands", {})
    if not isinstance(raw, dict):
        raise ValueError("tui_commands must be an object")
    result = {}
    for name, entry in raw.items():
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", name) or name in POLICY_COMMAND_RESERVED:
            raise ValueError(f"invalid or reserved TUI command name: {name}")
        if not isinstance(entry, dict) or set(entry) - {"handler", "args", "help", "help_details", "timeout_s", "effect"}:
            raise ValueError(f"invalid command declaration: {name}")
        handler, args = entry.get("handler"), entry.get("args")
        if (not isinstance(handler, str) or not handler.isidentifier()
                or handler.startswith('_') or handler in _CORE_METHODS):
            raise ValueError(f"{name}: handler must name a public policy command method")
        if not isinstance(args, list) or len(args) > 64:
            raise ValueError(f"{name}: args must be a bounded list")
        parameters = [normalize_parameter(arg) for arg in args]
        timeout = entry.get("timeout_s", -1)
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or (timeout != -1 and timeout <= 0):
            raise ValueError(f"{name}: timeout_s must be -1 or a positive finite number")
        help_text = help_string(entry.get("help", ""), f'{name}.help')
        if "effect" in entry and entry["effect"] not in COMMAND_EFFECTS:
            raise ValueError(f"{name}: expected one of {COMMAND_EFFECTS} for effect")
        result[name] = {"handler": handler, "args": [executable_type(p) for p in parameters],
                        "parameters": parameters, "help": help_text, "timeout_s": timeout}
        if "effect" in entry:
            result[name]["effect"] = entry["effect"]
        if 'help_details' in entry:
            result[name]['help_details'] = normalize_help_details(entry['help_details'])
    return result


def command_usage(name, spec):
    names = [p['name'] for p in spec['parameters']] if 'parameters' in spec else spec['args']
    return " ".join([name, *(f"<{arg}>" for arg in names)])


def validate_arguments(args, spec):
    if not isinstance(args, list) or len(args) != len(spec["args"]):
        raise ValueError("command argument count differs from declaration")
    for value, kind in zip(args, spec["args"]):
        valid = (type(value) is str if kind == "str" else
                 type(value) is int if kind == "int" else
                 type(value) is bool if kind == "bool" else
                 type(value) in (int, float) and math.isfinite(value))
        if not valid:
            raise ValueError(f"invalid {kind} argument")
    return args


def parse_command(line, specs):
    words = shlex.split(line)
    if not words or words[0] not in specs:
        raise ValueError("unknown policy command")
    name, raw = words[0], words[1:]
    spec = specs[name]
    try:
        if len(raw) != len(spec["args"]):
            raise ValueError("wrong argument count")
        args = []
        for value, kind in zip(raw, spec["args"]):
            if kind == "str":
                converted = value
            elif kind == "int":
                if not re.fullmatch(r"[+-]?[0-9]+", value):
                    raise ValueError("expected decimal integer")
                converted = int(value, 10)
            elif kind == "float":
                converted = float(value)
            else:
                if value.lower() not in ("true", "false"):
                    raise ValueError("expected true/false")
                converted = value.lower() == "true"
            args.append(converted)
        return name, validate_arguments(args, spec)
    except ValueError as exc:
        raise ValueError(f"{exc}; usage: {command_usage(name, spec)}") from exc


def resolve_handlers(policy, specs):
    from .policy import BasePolicy
    if not isinstance(policy, BasePolicy):
        raise TypeError("command handlers require a BasePolicy instance")
    result = {}
    for name, spec in specs.items():
        handler = spec['handler']
        if handler.startswith('_') or handler in _CORE_METHODS:
            raise ValueError(f"{name}: lifecycle/private methods cannot be commands")
        function = getattr(policy, handler, None)
        if (not inspect.ismethod(function) or function.__self__ is not policy
                or inspect.iscoroutinefunction(function)
                or inspect.isasyncgenfunction(function) or inspect.isgeneratorfunction(function)):
            raise ValueError(f"{name}: missing synchronous handler {spec['handler']}")
        try:
            inspect.signature(function).bind(*(_TYPES[kind] for kind in spec["args"]))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{name}: handler must accept declared arguments: {exc}") from exc
        result[name] = function
    return result
