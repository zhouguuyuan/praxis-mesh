"""Public third-party Runtime contract and trusted host registration; never import code from project settings."""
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
        raise ValueError("Runtime name must be a lowercase-letter-led identifier, not a command or import path")
    return value


class RuntimeRegistry:
    """Registry retains only explicitly supplied host callables; unregister never kills in-flight instances."""
    def __init__(self):
        self._entries: dict[str, RuntimeRegistration] = {}
        self._lock = threading.RLock()

    def register(self, name, factory, *, requires_configuration=False, builtin=False):
        name = runtime_name(name)
        if not callable(factory) or type(requires_configuration) is not bool or type(builtin) is not bool:
            raise ValueError("Runtime factory must be a trusted host callable and registration flags must be bool")
        with self._lock:
            if name in self._entries:
                raise ValueError(f"Runtime {name} already registered; implicit overwrite forbidden")
            self._entries[name] = RuntimeRegistration(name, factory, requires_configuration, builtin)

    def unregister(self, name):
        with self._lock:
            entry = self._entry(name)
            if entry.builtin:
                raise ValueError("Built-in Runtimes cannot be removed by unregistering third-party extensions")
            del self._entries[name]

    def _entry(self, name):
        name = runtime_name(name)
        try:
            return self._entries[name]
        except KeyError as exc:
            raise ValueError(f"Runtime not registered:{name}; trusted hosts must call RuntimeRegistry.register") from exc

    def names(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._entries)

    def create(self, name, home: str | Path, *, required_capabilities: Iterable[str] = (), **options) -> AgentRuntime:
        with self._lock:
            entry = self._entry(name)
        required = tuple(required_capabilities)
        if isinstance(required_capabilities, str) or any(not isinstance(key, str) or not key for key in required):
            raise ValueError("required_capabilities must be an array of capability names")
        adapter = entry.factory(home, **options)
        try:
            for method in ("capabilities", "start", "send", "events", "wait", "resume", "cancel", "close"):
                if not callable(getattr(adapter, method, None)):
                    raise ValueError(f"Runtime {name} Missing public interface {method}")
            capabilities = adapter.capabilities()
            if not isinstance(capabilities, dict) or capabilities.get("runtime") != name:
                raise ValueError("Runtime capabilities must return an object with its actual registered name, not an alias as execution identity")
            for key in ("start", "send", "events", "resume", "cancel"):
                if type(capabilities.get(key)) is not bool:
                    raise ValueError(f"Runtime must explicitly declare {key} capability; unknown cannot masquerade as False or True")
            missing = [key for key in required if capabilities.get(key) is not True]
            if missing:
                raise NotImplementedError("Selected Runtime lacks required capabilities:" + ", ".join(missing))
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
                               "detail": "requires explicit resource configuration; no instance created or service called"})
                continue
            adapter = self.create(entry.name, home)
            try:
                result.append({**adapter.capabilities(), "configured": True})
            finally:
                adapter.close()
        return result
