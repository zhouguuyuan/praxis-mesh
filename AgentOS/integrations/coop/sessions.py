"""coop 会话池适配层：把「谁还活着」交给 coop 自己判，⛔ 本层不另造 TTL。

判活口径的唯一权威是 `AgentOS/cooplib.py::alive_sessions`（名片 fs mtime ≤ TTL）；兼容旧发行布局。
这里只做两件事：找到那个模块、把结果翻成 `set[str]`；⛔ 不复制它的阈值、不解析名片正文。
"""
from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

_AGENTOS_DIR = Path(__file__).resolve().parents[2]
DEFAULT_COOP_ROOT = str(_AGENTOS_DIR / "coop")
# 与 handoff_hook 的发行选择一致：根源码优先；仅在根源码不存在时兼容旧布局。
_COOPLIB = next((str(path) for path in (
    _AGENTOS_DIR / "cooplib.py", _AGENTOS_DIR / "coop/tools/cooplib.py",
) if path.is_file()), str(_AGENTOS_DIR / "cooplib.py"))
#: 只在 `sys.modules` 里用这个名字：⛔ 不占 `cooplib` 这个名字，避免与其它加载者互相顶替。
_MODULE_NAME = "agentos_cooplib"


def _cooplib():
    """按文件路径加载 cooplib（它不是包，`import cooplib` 拿不到）。"""
    if _MODULE_NAME in sys.modules:
        return sys.modules[_MODULE_NAME]
    spec = importlib.util.spec_from_file_location(_MODULE_NAME, _COOPLIB)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载 cooplib：{_COOPLIB}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[_MODULE_NAME] = module
    spec.loader.exec_module(module)
    return module


def live_session_ids(coop_root: str = "", ttl_min: float | None = None) -> tuple[set[str], str]:
    """`(活的会话 id, 说明)`；拿不到判活能力时返回 `(set(), 原因)`，⛔ 不谎报成「全部死亡」。

    没装 coop 的移植场景是合法的：此时「会话是否存活」未知，调用方必须保持 UNKNOWN。
    """
    root = coop_root or DEFAULT_COOP_ROOT
    if not os.path.isfile(_COOPLIB):
        return set(), f"coop 判活能力不存在（{_COOPLIB}）"
    try:
        module = _cooplib()
    except Exception as exc:  # noqa: BLE001 - 任意加载失败均须保留 UNKNOWN，不等于没有活会话
        return set(), f"cooplib 加载失败：{type(exc).__name__}: {exc}"
    try:
        alive = module.alive_sessions(Path(root).resolve(),
                                      module.DEFAULT_TTL_MIN if ttl_min is None else ttl_min)
    except Exception as exc:  # noqa: BLE001 - 判活失败返回原因，由调用方维持 UNKNOWN
        return set(), f"会话判活执行失败：{type(exc).__name__}: {exc}"
    return {row["session"] for row in alive}, ""
