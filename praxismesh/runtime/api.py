"""第三方 Runtime 的公开契约与可信宿主注册；不从项目配置导入代码。"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import threading
from typing import Callable, Iterable, Iterator, Protocol, TYPE_CHECKING

if TYPE_CHECKING:
    from .process import ProcessResult, RuntimeEvent, RuntimeRequest


class AgentRuntime(Protocol):
    def capabilities(self) -> dict: ...
    def start(self, request: RuntimeRequest): ...
    def send(self, run_id: str, content: str): ...
    def events(self, run_id: str) -> Iterator[RuntimeEvent]: ...
    def wait(self, run_id: str) -> ProcessResult: ...
    def resume(self, request: RuntimeRequest): ...
    def cancel(self, run_id: str) -> bool: ...
    def close(self): ...


@dataclass(frozen=True)
class RuntimeRegistration:
    name: str
    factory: Callable[..., AgentRuntime]
    requires_configuration: bool = False
    builtin: bool = False


def runtime_name(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9_.-]{0,99}", value):
        raise ValueError("Runtime 名称须为小写字母开头的明确标识，不能是命令或导入路径")
    return value


class RuntimeRegistry:
    """注册表仅保存宿主显式传入的 callable；卸载不杀死已在途实例。"""
    def __init__(self):
        self._entries: dict[str, RuntimeRegistration] = {}
        self._lock = threading.RLock()

    def register(self, name, factory, *, requires_configuration=False, builtin=False):
        name = runtime_name(name)
        if not callable(factory) or type(requires_configuration) is not bool or type(builtin) is not bool:
            raise ValueError("Runtime factory 必须是可信宿主提供的 callable，注册开关须为 bool")
        with self._lock:
            if name in self._entries:
                raise ValueError(f"Runtime {name} 已注册，不能隐式覆盖")
            self._entries[name] = RuntimeRegistration(name, factory, requires_configuration, builtin)

    def unregister(self, name):
        with self._lock:
            entry = self._entry(name)
            if entry.builtin:
                raise ValueError("不能通过卸载第三方扩展删除内置 Runtime")
            del self._entries[name]

    def _entry(self, name):
        name = runtime_name(name)
        try:
            return self._entries[name]
        except KeyError as exc:
            raise ValueError(f"Runtime 未注册：{name}；请由可信宿主调用 RuntimeRegistry.register") from exc

    def names(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._entries)

    def create(self, name, home: str | Path, *, required_capabilities: Iterable[str] = (), **options) -> AgentRuntime:
        with self._lock:
            entry = self._entry(name)
        required = tuple(required_capabilities)
        if isinstance(required_capabilities, str) or any(not isinstance(key, str) or not key for key in required):
            raise ValueError("required_capabilities 必须是能力名称数组")
        adapter = entry.factory(home, **options)
        try:
            for method in ("capabilities", "start", "send", "events", "wait", "resume", "cancel", "close"):
                if not callable(getattr(adapter, method, None)):
                    raise ValueError(f"Runtime {name} 缺少公开接口 {method}")
            capabilities = adapter.capabilities()
            if not isinstance(capabilities, dict) or capabilities.get("runtime") != name:
                raise ValueError("Runtime 能力必须返回对象并声明实际注册名称，不把别名当运行身份")
            for key in ("start", "send", "events", "resume", "cancel"):
                if type(capabilities.get(key)) is not bool:
                    raise ValueError(f"Runtime 必须明确声明 {key} 能力；未知不能冒充 False 或 True")
            missing = [key for key in required if capabilities.get(key) is not True]
            if missing:
                raise NotImplementedError("选定 Runtime 不支持必需能力：" + ", ".join(missing))
            return adapter
        except BaseException:
            close = getattr(adapter, "close", None)
            if callable(close):
                close()
            raise

    def discover(self, home, *, include_unconfigured=True) -> list[dict]:
        with self._lock:
            entries = tuple(self._entries.values())
        result = []
        for entry in entries:
            if entry.requires_configuration:
                if not include_unconfigured:
                    continue
                result.append({"runtime": entry.name, "configured": False, "installed": None,
                               "detail": "须显式提供资源配置；尚未实例化或调用服务"})
                continue
            adapter = self.create(entry.name, home)
            try:
                result.append({**adapter.capabilities(), "configured": True})
            finally:
                adapter.close()
        return result
