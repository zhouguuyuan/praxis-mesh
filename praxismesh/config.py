"""可选配置合并：默认值 < 用户配置 < 项目配置 < 显式参数。"""
from __future__ import annotations

from pathlib import Path
import math
import tomllib

DEFAULTS = {"runtime": None, "model": None, "timeout": 600.0}


def _read(path: Path, available_runtimes=None) -> dict:
    if not path.exists():
        return {}
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 64 * 1024:
        raise ValueError(f"配置必须是有界普通文件，不能是链接：{path}")
    with path.open("rb") as stream:
        result = tomllib.load(stream)
    if set(result) - {"runtime", "model", "timeout"}:
        raise ValueError(f"配置包含未知或不允许的设置：{path}；权限、凭据、执行命令和上线授权不从项目配置读取")
    if available_runtimes is None:
        from .runtime import runtime_names
        available_runtimes = runtime_names()
    if "runtime" in result and result["runtime"] not in available_runtimes:
        raise ValueError("runtime 必须是宿主已注册的适配器名称；不从项目配置导入实现")
    model = result.get("model")
    if model is not None and (not isinstance(model, str) or not model.strip() or model.startswith("-") or any(ord(c) < 32 for c in model)):
        raise ValueError("model 必须是原生模型名称，不能是命令选项")
    timeout = result.get("timeout")
    if timeout is not None and (type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0):
        raise ValueError("timeout 必须是有限正数")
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
