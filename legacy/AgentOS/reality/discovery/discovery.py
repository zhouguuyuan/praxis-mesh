"""工程现实发现：**仓库里实际有哪些源文件、哪些是进程入口**。

只读：走 `git ls-files --cached --others --exclude-standard`，与 `reality/snapshots.py` 同一口径，
⛔ 不遍历数据卷、不读二进制/大件，也不把目录名当成能力。
"""
from __future__ import annotations

import os
import re
import subprocess

from AgentOS.core.errors import AgentOSError

SCHEMA = "agentos.reality-discovery/1"

_LANGUAGES = {".py": "python", ".rs": "rust", ".js": "javascript", ".ts": "typescript",
              ".sh": "shell"}
_MAIN_GUARD = re.compile(rb"^if\s+__name__\s*==\s*[\"']__main__[\"']\s*:", re.MULTILINE)
MAX_SOURCE_BYTES = 512 * 1024


def _git_paths(repo_root: str) -> list[str]:
    try:
        output = subprocess.run(
            ["git", "-C", repo_root, "ls-files", "--cached", "--others",
             "--exclude-standard", "-z"], check=True, capture_output=True).stdout
    except (OSError, subprocess.CalledProcessError) as exc:
        raise AgentOSError(f"无法枚举仓库文件：{exc}") from exc
    return [os.fsdecode(path) for path in output.split(b"\0") if path]


def module_name(relative: str) -> str:
    """`pkg/mod.py` → `pkg.mod`；`pkg/__init__.py` → `pkg`。"""
    stem = relative[:-3] if relative.endswith(".py") else relative
    parts = stem.split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _is_entry_point(relative: str, head: bytes) -> bool:
    if relative.endswith("__main__.py") or relative in ("manage.py", "conftest.py"):
        return True
    return bool(_MAIN_GUARD.search(head))


def is_test_module(relative: str) -> bool:
    """测试件单列：它们本来就没有生产 import 方，⛔ 不能和生产孤儿混成一堆。"""
    parts = relative.split("/")
    name = parts[-1]
    return ("tests" in parts[:-1] or name.startswith("test_") or name.endswith("_test.py")
            or name == "conftest.py")


def scan(repo_root: str) -> dict:
    """返回源文件清单与入口清单；⛔ 不读取超出大小上限的件。"""
    repo_root = os.path.abspath(repo_root)
    languages: dict[str, int] = {}
    modules: list[dict] = []
    entry_points: list[str] = []
    skipped: list[str] = []
    for relative in _git_paths(repo_root):
        language = _LANGUAGES.get(os.path.splitext(relative)[1])
        if language is None:
            continue
        languages[language] = languages.get(language, 0) + 1
        path = os.path.join(repo_root, relative)
        if not os.path.isfile(path) or os.path.islink(path):
            continue
        try:
            with open(path, "rb") as handle:
                head = handle.read(MAX_SOURCE_BYTES)
            size = os.path.getsize(path)
        except OSError:
            skipped.append(relative)
            continue
        entry = _is_entry_point(relative, head) if language == "python" else False
        if size > MAX_SOURCE_BYTES:
            skipped.append(relative)
        if language == "python":
            modules.append({"path": relative, "module": module_name(relative),
                            "entry_point": entry, "test": is_test_module(relative),
                            "bytes": size, "parsed": size <= MAX_SOURCE_BYTES})
        if entry:
            entry_points.append(relative)
    return {
        "schema": SCHEMA,
        "repo_root": repo_root,
        "source_files": sum(languages.values()),
        "languages": dict(sorted(languages.items())),
        "python_modules": modules,
        "entry_points": sorted(entry_points),
        "skipped_unreadable_or_oversized": sorted(skipped),
    }
