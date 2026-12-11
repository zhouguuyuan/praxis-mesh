"""公开 Plugin SDK：仅宿主注册可信处理函数，安装包不被 import。

第三方声明式数据通过受限内建处理器消费；宿主能力的回调仍须执行自身原生审批。
这里的权限集合是能力调用约束，不是 OS 沙箱或资金/上线批准。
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
        raise PluginError("invalid_permission", "权限必须是集合，不接受字符串或通配符")
    try:
        result = frozenset(values)
    except TypeError as exc:
        raise PluginError("invalid_permission", "权限必须是已知字符串集合") from exc
    if not result <= PERMISSIONS:
        raise PluginError("invalid_permission", "权限包含未知值")
    return result


def _data(value, limit: int = 64 * 1024):
    try:
        raw = json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
    except (ValueError, TypeError, RecursionError) as exc:
        raise PluginError("invalid_data", "插件参数/结果必须是 JSON 数据") from exc
    if len(raw) > limit:
        raise PluginError("data_limit", "插件参数/结果超过 64 KiB")
    return deepcopy(value)


class HostServices:
    """Core/官方插件显式提供的能力目录；不解析 Python entry point 或 Shell 命令。"""

    def __init__(self):
        self._capabilities: dict[str, Registration] = {}

    def register(self, name: str, callback: Callable, *, required_permissions=()) -> None:
        identifier(name, "capability")
        if not callable(callback) or name in self._capabilities:
            raise PluginError("registration_conflict", "能力回调无效或名称已登记")
        self._capabilities[name] = Registration(callback, _permissions(required_permissions))

    def capabilities(self) -> list[dict]:
        return [{"name": name, "required_permissions": sorted(reg.required_permissions)}
                for name, reg in sorted(self._capabilities.items())]

    async def invoke(self, name: str, arguments: dict, invocation: Invocation):
        reg = self._capabilities.get(name)
        if reg is None:
            raise UnsupportedPlugin(f"宿主没有提供能力 {name!r}；不会退化成命令执行")
        if not reg.required_permissions <= invocation.permissions:
            raise PluginError("permission_denied", f"能力 {name!r} 缺少已声明且已授予的权限")
        if not isinstance(arguments, dict):
            raise PluginError("invalid_data", "能力参数必须是对象")
        result = reg.callback(_data(arguments), invocation)
        if inspect.isawaitable(result):
            result = await result
        return _data(result)


class PluginSDK:
    """扩展点 SDK；注册函数只能来自宿主可信代码，不能来自安装包自动发现。"""

    def __init__(self):
        self._handlers: dict[tuple[str, str], Registration] = {}
        self.register_handler("context_provider", "context.template", _template)
        self.register_handler("workflow", "workflow.sequence", _sequence)
        for point in ("tool", "integration", "analyzer", "trigger", "runtime"):
            self.register_handler(point, "capability.call", _capability)

    def register_handler(self, point: str, name: str, callback: Callable, *, required_permissions=()):
        if point not in EXTENSION_POINTS:
            raise PluginError("invalid_extension", "未知扩展点")
        identifier(name, "handler")
        key = point, name
        if not callable(callback) or key in self._handlers:
            raise PluginError("registration_conflict", "处理器回调无效或已登记")
        self._handlers[key] = Registration(callback, _permissions(required_permissions))

    def support(self, extension: Extension) -> dict:
        if extension.kind == "process":
            return {"supported": False, "reason": "PluginSDK 不直接执行进程；须由 PluginManager 显式配置 OS 沙箱"}
        if (extension.point, extension.handler) not in self._handlers:
            return {"supported": False, "reason": f"宿主未注册 {extension.point}/{extension.handler} 处理器"}
        return {"supported": True, "reason": "可信宿主处理器消费声明式数据；不导入安装包代码"}

    async def invoke(self, invocation: Invocation, host: HostServices | None = None):
        support = self.support(invocation.extension)
        if not support["supported"]:
            raise UnsupportedPlugin(support["reason"])
        reg = self._handlers[invocation.extension.point, invocation.extension.handler]
        if not reg.required_permissions <= invocation.permissions:
            raise PluginError("permission_denied", "插件未声明或未获授处理器需要的权限")
        result = reg.callback(invocation, host)
        if inspect.isawaitable(result):
            result = await result
        return _data(result)


def _template(invocation: Invocation, host: HostServices | None):
    config = invocation.extension.config
    if config.keys() != {"template"} or not isinstance(config["template"], str):
        raise PluginError("invalid_config", "context.template 仅接受 template 文本配置")
    if any(not isinstance(key, str) or not isinstance(value, (str, int, float, bool))
           for key, value in invocation.arguments.items()):
        raise PluginError("invalid_data", "模板变量只接受显式标量数据")
    template = Template(config["template"])
    variables = {key: str(value) for key, value in invocation.arguments.items()}
    # 在构造结果前按标准Template词法计算真实输出上限，阻止重复变量把小输入放大到GB。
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
                raise PluginError("data_limit", "模板渲染结果超过 64 KiB；未构造超限输出")
            offset = match.end()
        if size + len(template.template[offset:].encode("utf-8")) > 64 * 1024:
            raise PluginError("data_limit", "模板渲染结果超过 64 KiB")
        content = template.substitute(variables)
    except PluginError:
        raise
    except (KeyError, ValueError) as exc:
        raise PluginError("missing_template_argument", "模板变量缺失或语法不合法；请显式传入所需值") from exc
    return {"kind": "context", "content": content, "instruction_priority": "data_only",
            "source": f"plugin:{invocation.plugin_id}@{invocation.version}/{invocation.extension.id}"}


async def _call(host: HostServices | None, invocation: Invocation, capability: str, arguments: dict):
    if host is None:
        raise UnsupportedPlugin("此扩展需要 HostServices；尚未接入平台能力，不会另建执行器")
    identifier(capability, "capability")
    return await host.invoke(capability, arguments, invocation)


async def _capability(invocation: Invocation, host: HostServices | None):
    config = invocation.extension.config
    if not {"capability"} <= config.keys() or config.keys() - {"capability", "arguments"}:
        raise PluginError("invalid_config", "capability.call 仅接受 capability/arguments 配置")
    defaults = config.get("arguments", {})
    if not isinstance(defaults, dict):
        raise PluginError("invalid_config", "默认 arguments 必须是对象")
    return await _call(host, invocation, config["capability"], {**defaults, **invocation.arguments})


async def _sequence(invocation: Invocation, host: HostServices | None):
    config = invocation.extension.config
    steps = config.get("steps")
    if config.keys() != {"steps"} or not isinstance(steps, list) or not 1 <= len(steps) <= 32:
        raise PluginError("invalid_config", "workflow.sequence 需要 1..32 个显式能力步骤")
    for step in steps:
        if (not isinstance(step, dict) or step.keys() - {"capability", "arguments"}
                or "capability" not in step or not isinstance(step.get("arguments", {}), dict)):
            raise PluginError("invalid_config", "步骤仅接受 capability/arguments")
        identifier(step["capability"], "capability")
    results = []
    for step in steps:
        # 步骤按依赖串行；错误/拒绝直接传播，不重试、不继续有依赖的后继步骤。
        results.append(await _call(host, invocation, step["capability"], step.get("arguments", {})))
    return {"steps": results, "instruction_priority": "data_only"}
