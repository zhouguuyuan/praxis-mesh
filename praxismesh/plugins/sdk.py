"""Public Plugin SDK: trusted handlers are registered by hosts only; installed packages are never imported.

Restricted built-in handlers consume third-party declarative data; host-capability callbacks still enforce native approvals.
These permissions constrain capability calls; they are not an OS sandbox or spending/go-live approval.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import inspect
import json
from string import Template
from typing import Callable

from .manifest import EXTENSION_POINTS, PERMISSIONS, Extension, PluginError, UnsupportedPlugin, identifier


@dataclass(frozen=True)
class Invocation:
    plugin_id: str
    version: str
    extension: Extension
    arguments: dict
    permissions: frozenset[str]


@dataclass(frozen=True)
class Registration:
    callback: Callable
    required_permissions: frozenset[str]


def _permissions(values) -> frozenset[str]:
    if isinstance(values, str):
        raise PluginError("invalid_permission", "Permissions must be a set, not a string or wildcard")
    try:
        result = frozenset(values)
    except TypeError as exc:
        raise PluginError("invalid_permission", "Permissions must be a set of known strings") from exc
    if not result <= PERMISSIONS:
        raise PluginError("invalid_permission", "Permissions contain unknown values")
    return result


def _data(value, limit: int = 64 * 1024):
    try:
        raw = json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
    except (ValueError, TypeError, RecursionError) as exc:
        raise PluginError("invalid_data", "Plugin arguments/results must be JSON data") from exc
    if len(raw) > limit:
        raise PluginError("data_limit", "Plugin arguments/results exceed 64 KiB")
    return deepcopy(value)


class HostServices:
    """Capability catalog explicitly supplied by Core/official plugins; never resolve Python entry points or Shell commands."""

    def __init__(self):
        self._capabilities: dict[str, Registration] = {}

    def register(self, name: str, callback: Callable, *, required_permissions=()) -> None:
        identifier(name, "capability")
        if not callable(callback) or name in self._capabilities:
            raise PluginError("registration_conflict", "Invalid capability callback or name already registered")
        self._capabilities[name] = Registration(callback, _permissions(required_permissions))

    def capabilities(self) -> list[dict]:
        return [{"name": name, "required_permissions": sorted(reg.required_permissions)}
                for name, reg in sorted(self._capabilities.items())]

    async def invoke(self, name: str, arguments: dict, invocation: Invocation):
        reg = self._capabilities.get(name)
        if reg is None:
            raise UnsupportedPlugin(f"Host does not provide capability {name!r}; command execution is not a fallback")
        if not reg.required_permissions <= invocation.permissions:
            raise PluginError("permission_denied", f"Capability {name!r} lacks declared and granted permissions")
        if not isinstance(arguments, dict):
            raise PluginError("invalid_data", "Capability arguments must be an object")
        result = reg.callback(_data(arguments), invocation)
        if inspect.isawaitable(result):
            result = await result
        return _data(result)


class PluginSDK:
    """Extension-point SDK; registered callbacks come from trusted host code, never installed-package discovery."""

    def __init__(self):
        self._handlers: dict[tuple[str, str], Registration] = {}
        self.register_handler("context_provider", "context.template", _template)
        self.register_handler("workflow", "workflow.sequence", _sequence)
        for point in ("tool", "integration", "analyzer", "trigger", "runtime"):
            self.register_handler(point, "capability.call", _capability)

    def register_handler(self, point: str, name: str, callback: Callable, *, required_permissions=()):
        if point not in EXTENSION_POINTS:
            raise PluginError("invalid_extension", "Unknown extension point")
        identifier(name, "handler")
        key = point, name
        if not callable(callback) or key in self._handlers:
            raise PluginError("registration_conflict", "Invalid handler callback or already registered")
        self._handlers[key] = Registration(callback, _permissions(required_permissions))

    def support(self, extension: Extension) -> dict:
        if extension.kind == "process":
            return {"supported": False, "reason": "PluginSDK does not execute processes directly; PluginManager must explicitly configure an OS sandbox"}
        if (extension.point, extension.handler) not in self._handlers:
            return {"supported": False, "reason": f"Host has not registered {extension.point}/{extension.handler} handler"}
        return {"supported": True, "reason": "Trusted host handler consumes declarative data without importing package code"}

    async def invoke(self, invocation: Invocation, host: HostServices | None = None):
        support = self.support(invocation.extension)
        if not support["supported"]:
            raise UnsupportedPlugin(support["reason"])
        reg = self._handlers[invocation.extension.point, invocation.extension.handler]
        if not reg.required_permissions <= invocation.permissions:
            raise PluginError("permission_denied", "Plugin lacks declared/granted permissions required by the handler")
        result = reg.callback(invocation, host)
        if inspect.isawaitable(result):
            result = await result
        return _data(result)


def _template(invocation: Invocation, host: HostServices | None):
    config = invocation.extension.config
    if config.keys() != {"template"} or not isinstance(config["template"], str):
        raise PluginError("invalid_config", "context.template accepts template text configuration only")
    if any(not isinstance(key, str) or not isinstance(value, (str, int, float, bool))
           for key, value in invocation.arguments.items()):
        raise PluginError("invalid_data", "Template variables accept explicit scalar data only")
    template = Template(config["template"])
    variables = {key: str(value) for key, value in invocation.arguments.items()}
    # Compute the actual output bound using standard Template syntax before construction; repeated variables must not amplify small input to gigabytes.
    offset, size = 0, 0
    try:
        for match in template.pattern.finditer(template.template):
            size += len(template.template[offset:match.start()].encode("utf-8"))
            name = match.group("named") or match.group("braced")
            if name is not None:
                size += len(variables[name].encode("utf-8"))
            elif match.group("escaped") is not None:
                size += 1
            else:
                raise ValueError("invalid Template token")
            if size > 64 * 1024:
                raise PluginError("data_limit", "Rendered template exceeds 64 KiB; oversized output was not constructed")
            offset = match.end()
        if size + len(template.template[offset:].encode("utf-8")) > 64 * 1024:
            raise PluginError("data_limit", "Rendered template exceeds 64 KiB")
        content = template.substitute(variables)
    except PluginError:
        raise
    except (KeyError, ValueError) as exc:
        raise PluginError("missing_template_argument", "Missing template variable or invalid syntax; explicitly supply required values") from exc
    return {"kind": "context", "content": content, "instruction_priority": "data_only",
            "source": f"plugin:{invocation.plugin_id}@{invocation.version}/{invocation.extension.id}"}


async def _call(host: HostServices | None, invocation: Invocation, capability: str, arguments: dict):
    if host is None:
        raise UnsupportedPlugin("This extension requires HostServices; platform capabilities are not connected and no alternate executor is created")
    identifier(capability, "capability")
    return await host.invoke(capability, arguments, invocation)


async def _capability(invocation: Invocation, host: HostServices | None):
    config = invocation.extension.config
    if not {"capability"} <= config.keys() or config.keys() - {"capability", "arguments"}:
        raise PluginError("invalid_config", "capability.call accepts capability/arguments configuration only")
    defaults = config.get("arguments", {})
    if not isinstance(defaults, dict):
        raise PluginError("invalid_config", "Default arguments must be an object")
    return await _call(host, invocation, config["capability"], {**defaults, **invocation.arguments})


async def _sequence(invocation: Invocation, host: HostServices | None):
    config = invocation.extension.config
    steps = config.get("steps")
    if config.keys() != {"steps"} or not isinstance(steps, list) or not 1 <= len(steps) <= 32:
        raise PluginError("invalid_config", "workflow.sequence requires 1..32 explicit capability steps")
    for step in steps:
        if (not isinstance(step, dict) or step.keys() - {"capability", "arguments"}
                or "capability" not in step or not isinstance(step.get("arguments", {}), dict)):
            raise PluginError("invalid_config", "Steps accept capability/arguments only")
        identifier(step["capability"], "capability")
    results = []
    for step in steps:
        # Execute dependent steps serially; propagate errors/denials without retrying or running dependent successors.
        results.append(await _call(host, invocation, step["capability"], step.get("arguments", {})))
    return {"steps": results, "instruction_priority": "data_only"}
