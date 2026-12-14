"""Optional configuration precedence: defaults < user configuration < project configuration < explicit arguments."""
from __future__ import annotations

from pathlib import Path
import math
import tomllib

DEFAULTS = {"runtime": None, "model": None, "timeout": 600.0}


def _read(path: Path, available_runtimes=None) -> dict:
    if not path.exists():
        return {}
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 64 * 1024:
        raise ValueError(f"Configuration must be a bounded regular file, not a link:{path}")
    with path.open("rb") as stream:
        result = tomllib.load(stream)
    if set(result) - {"runtime", "model", "timeout"}:
        raise ValueError(f"Configuration contains unknown or forbidden settings:{path}; project configuration cannot supply permissions, credentials, execution commands or deployment authorization")
    if available_runtimes is None:
        from .runtime import runtime_names
        available_runtimes = runtime_names()
    if "runtime" in result and result["runtime"] not in available_runtimes:
        raise ValueError("runtime must name a host-registered adapter; project configuration cannot import implementations")
    model = result.get("model")
    if model is not None and (not isinstance(model, str) or not model.strip() or model.startswith("-") or any(ord(c) < 32 for c in model)):
        raise ValueError("model must be a native model name, not a command option")
    timeout = result.get("timeout")
    if timeout is not None and (type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0):
        raise ValueError("timeout must be finite and positive")
    return result


def resolve(home: str | Path, workspace_root: str | Path | None = None, *, available_runtimes=None, **explicit) -> dict:
    if available_runtimes is None:
        from .runtime import runtime_names
        available_runtimes = runtime_names(home)
    result = dict(DEFAULTS)
    result.update(_read(Path(home) / "config.toml", available_runtimes))
    if workspace_root is not None:
        result.update(_read(Path(workspace_root) / ".praxismesh.toml", available_runtimes))
    result.update({key: value for key, value in explicit.items() if value is not None})
    return result
