"""Read-only deterministic three-layer Project Map; maps are not execution gates or higher-priority instructions.

References old discovery’s Git/path boundaries, Aider symbol extraction and Repomix compressed projections.
No third-party implementation is copied. Use standard Python AST; absent language analyzers remain explicitly unknown.
"""
from __future__ import annotations

import ast
from copy import deepcopy
from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import stat
import subprocess
import tempfile
import time
import tomllib
from typing import Any
import uuid

from .intelligence_parsers import SyntaxParsers, relative_targets

SCHEMA = "agentos.project-map/1"
_NAMESPACE = uuid.UUID("dc9cc61b-56c1-4ddc-9185-a86e359b459a")
_EXCLUDED_DIRS = {
    ".git", ".hg", ".svn", ".venv", "venv", "env", "__pycache__",
    "node_modules", "vendor", "dist", "build", "target", "coverage",
    "secrets", "secret", "credentials", "logs", "tmp", "temp",
}
_ALLOWED_HIDDEN = {".github", ".gitignore", ".gitattributes", ".editorconfig", ".praxismesh.toml"}
_SECRET_SUFFIXES = {".pem", ".key", ".p12", ".pfx", ".keystore", ".sqlite", ".sqlite3", ".db"}
_ARTIFACT_SUFFIXES = {
    ".log", ".jsonl", ".csv", ".tsv", ".parquet", ".arrow", ".feather", ".npz", ".npy",
    ".pkl", ".pickle", ".pt", ".pth", ".safetensors", ".onnx", ".gz", ".zip", ".tar", ".7z",
    ".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".mp4", ".woff", ".woff2",
}
# Retain legacy directory aliases when excluding stored audit and evidence data.
_RECORD_DIRECTORIES = {"audit", "audits", "审计", "evidence", "证据", "results", "reports", "logs", "sessions", "runs"}
_TEXT_SUFFIXES = {
    ".py", ".pyi", ".js", ".jsx", ".ts", ".tsx", ".mts", ".cts", ".mjs", ".cjs", ".go", ".rs",
    ".java", ".c", ".h", ".cpp", ".hpp", ".sh", ".md", ".rst", ".txt", ".toml",
    ".json", ".yaml", ".yml", ".ini", ".cfg", ".xml", ".html", ".css", ".sql",
}
_LANGUAGE = {
    ".py": "python", ".pyi": "python", ".ts": "typescript", ".tsx": "typescript",
    ".mts": "typescript", ".cts": "typescript",
    ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".go": "go", ".rs": "rust", ".java": "java", ".sh": "shell",
    ".c": "c", ".cpp": "cpp", ".h": "c", ".hpp": "cpp",
}


@dataclass(frozen=True)
class Limits:
    """Bound actual reading/extraction work; over-budget results remain partial, never claimed complete."""

    max_files: int = 8000
    max_entries: int = 24000
    max_file_bytes: int = 256 * 1024
    max_total_bytes: int = 16 * 1024 * 1024
    max_depth: int = 24
    max_symbols_per_file: int = 2000

    def __post_init__(self):
        for name, value in asdict(self).items():
            if type(value) is not int or value <= 0:
                raise ValueError(f"{name} must be a positive integer")


def _id(kind: str, path: str) -> str:
    return f"{kind}_{uuid.uuid5(_NAMESPACE, kind + ':' + path).hex}"


def _excluded(name: str, *, directory: bool) -> bool:
    low = name.lower()
    if directory and low in _EXCLUDED_DIRS:
        return True
    if name.startswith(".") and name not in _ALLOWED_HIDDEN:
        return True
    if PurePosixPath(low).suffix in _SECRET_SUFFIXES or (not directory and PurePosixPath(low).suffix in _ARTIFACT_SUFFIXES):
        return True
    if (low in {"id_rsa", "id_ed25519", "auth.json", "accounts.json"}
            or re.search(r"(^|[._-])(secret|secrets|credential|credentials|token|tokens)([._-]|$)", low)
            or re.search(r"(^|[._-])(live|production|private)([._-]|$)", low)):
        return True
    return False


def _region(path: str) -> str:
    parts = PurePosixPath(path).parts
    if len(parts) == 1:
        return "."
    if parts[0] in {"src", "apps", "packages", "services", "modules"} and len(parts) > 2:
        return "/".join(parts[:2])
    return parts[0]


def _source_inventory(root: Path, limit: int) -> tuple[set[str] | None, dict]:
    """Git owns ignore rules; this module retains file-descriptor boundaries and reading budgets."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    argv = ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null",
            "-C", str(root), "ls-files", "-z", "--cached", "--", "."]
    metadata = {"source": "filesystem", "policy_revision": 2, "excluded": [], "truncated": False}
    try:
        # Temporary files avoid retaining huge repositories’ complete path lists in memory; never read Git objects or execute project code.
        with tempfile.TemporaryFile() as output:
            result = subprocess.run(argv, env=env, stdout=output, stderr=subprocess.DEVNULL,
                                    timeout=3, check=False)
            if result.returncode != 0:
                return None, metadata
            output.seek(0)
            cap = min(max(65536, limit * 1024), 16 * 1024 * 1024)
            raw = output.read(cap + 1)
        truncated = len(raw) > cap
        if truncated:
            raw = raw[:cap].rsplit(b"\0", 1)[0] + b"\0"
        blocked = set()
        root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            with os.scandir(root_fd) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False) and not _excluded(entry.name, directory=True):
                        fd = os.open(entry.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_fd)
                        try:
                            reason = _installation_boundary(fd)
                        finally:
                            os.close(fd)
                        if reason:
                            blocked.add(entry.name)
                            metadata["excluded"].append({"path": entry.name, "reason": reason})
        finally:
            os.close(root_fd)
        names = []
        for item in raw.split(b"\0"):
            if not item:
                continue
            name = os.fsdecode(item)
            path = PurePosixPath(name)
            if path.is_absolute() or ".." in path.parts:
                continue
            if (path.parts[0] in blocked
                    or any(_excluded(part, directory=True) for part in path.parts[:-1])
                    or _excluded(path.name, directory=False)):
                continue
            names.append(name)
            if len(names) > limit:
                truncated = True
                break
        metadata.update(source="git", truncated=truncated)
        return set(names[:limit]), metadata
    except (OSError, subprocess.TimeoutExpired):
        metadata["fallback_reason"] = "git_unavailable"
        return None, metadata


def _git_ignored(root: Path, paths: list[str]) -> set[str]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    result = subprocess.run(
        ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null",
         "-C", str(root), "check-ignore", "-z", "--stdin"],
        input=b"\0".join(os.fsencode(path) for path in paths) + b"\0",
        capture_output=True, env=env, timeout=2, check=False,
    )
    if result.returncode not in {0, 1}:
        raise OSError("Git ignore rules unavailable")
    return {os.fsdecode(path) for path in result.stdout.split(b"\0") if path}


def _installation_boundary(directory_fd: int) -> str | None:
    def present(name, *, directory=False):
        try:
            mode = os.stat(name, dir_fd=directory_fd, follow_symlinks=False).st_mode
            return stat.S_ISDIR(mode) if directory else stat.S_ISREG(mode) or stat.S_ISDIR(mode)
        except FileNotFoundError:
            return False
    if present(".git"):
        return "nested_repository"
    if present("pyvenv.cfg"):
        return "python_environment"
    # Detect combined legacy deployment markers, not directory names that could reject a legitimate AgentOS source package.
    if all(present(name, directory=True) for name in (".agentos", "core", "governance", "interfaces")):
        return "legacy_installation"
    return None


def _structure_summary(path: str, files: list[dict]) -> str:
    languages = sorted({row["language"] for row in files if row["language"] != "unknown"})
    name = "Project guidance and configuration" if path == "." else path
    kinds = "/".join(languages) if languages else "Documentation and configuration"
    tests = sum(row["test"] for row in files)
    return f"{name}: {len(files)} {kinds} files" + (f", including {tests} test files" if tests else "")


def _is_test(path: str) -> bool:
    p = PurePosixPath(path)
    return (any(part in {"tests", "test", "__tests__"} for part in p.parts[:-1])
            or p.name.startswith("test_") or p.stem.endswith(("_test", ".test", ".spec")))


def _symbol(node: ast.AST, name: str, kind: str, path: str) -> dict:
    return {
        "id": _id("symbol", path + "::" + name), "name": name, "kind": kind,
        "line": node.lineno, "end_line": node.end_lineno,
        "source": {"path": path, "line": node.lineno},
    }


def _python(raw: bytes, path: str, limit: int) -> dict:
    try:
        tree = ast.parse(raw, filename=path)
    except (SyntaxError, ValueError, RecursionError) as exc:
        return {"status": "parse_error", "parser": "python.ast", "symbols": [],
                "imports": [], "entrypoint": False,
                "diagnostic": {"kind": type(exc).__name__, "line": getattr(exc, "lineno", None)}}
    symbols, imports = [], []
    truncated = False
    # Bound recursion depth; traverse declaration/import statement containers, not huge expression trees.
    def statements(nodes: list[ast.stmt], prefix: str = "", depth: int = 0):
        nonlocal truncated
        if depth > 64:
            truncated = True
            return
        for node in nodes:
            if len(symbols) + len(imports) >= limit:
                truncated = True
                return
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                name = prefix + node.name
                kind = "class" if isinstance(node, ast.ClassDef) else "function"
                row = _symbol(node, name, kind, path)
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    row["async"] = isinstance(node, ast.AsyncFunctionDef)
                    row["parameters"] = [arg.arg for arg in (*node.args.posonlyargs, *node.args.args,
                                                              *node.args.kwonlyargs)]
                symbols.append(row)
                statements(node.body, name + ".", depth + 1)
            elif isinstance(node, ast.Import):
                remaining = max(0, limit - len(symbols) - len(imports))
                if len(node.names) > remaining:
                    truncated = True
                imports.extend({"module": a.name, "level": 0, "names": [], "line": node.lineno}
                               for a in node.names[:remaining])
            elif isinstance(node, ast.ImportFrom):
                imports.append({"module": node.module or "", "level": node.level,
                                "names": [a.name for a in node.names[:limit]], "line": node.lineno})
            else:
                for field in ("body", "orelse", "finalbody"):
                    body = getattr(node, field, None)
                    if isinstance(body, list):
                        statements(body, prefix, depth + 1)
                for handler in getattr(node, "handlers", ()):
                    statements(handler.body, prefix, depth + 1)
                for case in getattr(node, "cases", ()):
                    statements(case.body, prefix, depth + 1)
    statements(tree.body)
    entrypoint = any(
        isinstance(node, ast.If) and isinstance(node.test, ast.Compare)
        and isinstance(node.test.left, ast.Name) and node.test.left.id == "__name__"
        and len(node.test.ops) == 1 and isinstance(node.test.ops[0], ast.Eq)
        and len(node.test.comparators) == 1 and isinstance(node.test.comparators[0], ast.Constant)
        and node.test.comparators[0].value == "__main__"
        for node in tree.body
    )
    return {"status": "partial" if truncated else "analyzed", "parser": "python.ast",
            "symbols": symbols, "imports": imports, "entrypoint": entrypoint}


def _config(raw: bytes, path: str) -> dict:
    """Parse configuration data only; never import setup.py or execute scripts/project binaries."""
    name = PurePosixPath(path).name
    result: dict[str, Any] = {"status": "observed", "entries": [], "test_methods": [],
                              "dependencies": []}
    try:
        if name == "pyproject.toml":
            data = tomllib.loads(raw.decode("utf-8"))
            project = data.get("project", {})
            if not isinstance(project, dict):
                raise ValueError("project")
            for command, target in project.get("scripts", {}).items():
                if isinstance(command, str) and isinstance(target, str):
                    result["entries"].append({"kind": "console_script", "command": shlex.quote(command),
                                              "target": target, "source": path})
            if "pytest" in data.get("tool", {}):
                result["test_methods"].append({"command": "python -m pytest <test_file>",
                                                "source": path, "executed": False})
            for dependency in project.get("dependencies", []):
                if isinstance(dependency, str) and (match := re.match(r"[A-Za-z0-9_.-]+", dependency)):
                    result["dependencies"].append(match.group())
        elif name == "package.json":
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError("package")
            for script in data.get("scripts", {}):
                if not isinstance(script, str):
                    continue
                invocation = "npm run " + shlex.quote(script)
                row = {"command": invocation, "source": path, "executed": False}
                if script == "test" or script.startswith("test:"):
                    result["test_methods"].append(row)
                else:
                    result["entries"].append({**row, "kind": "package_script"})
            for section in ("dependencies", "devDependencies", "peerDependencies"):
                values = data.get(section, {})
                if isinstance(values, dict):
                    result["dependencies"].extend(key for key in values if isinstance(key, str))
        elif name in {"pytest.ini", "tox.ini"}:
            result["test_methods"].append({"command": "python -m pytest <test_file>",
                                            "source": path, "executed": False})
    except (ValueError, UnicodeError, TypeError, AttributeError):
        result["status"] = "parse_error"
    return result


def _git(root: Path) -> dict:
    """Read fixed Git metadata only; disable fsmonitor, avoid traversing .git and run no project hooks."""
    argv = ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null",
            "-C", str(root)]
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    try:
        top = subprocess.run([*argv, "rev-parse", "--show-toplevel"], env=env,
                             capture_output=True, timeout=2, check=False)
        if top.returncode != 0:
            return {"status": "not_repository", "head": None, "dirty": "unknown"}
        # Report the actual repository root even for directories inside parent repositories; never imply a separate repository.
        git_root = top.stdout.decode("utf-8", errors="replace").strip()
        head = subprocess.run([*argv, "rev-parse", "--verify", "HEAD"], env=env,
                              capture_output=True, timeout=2, check=False)
        value = head.stdout.decode("ascii", errors="replace").strip()
        return {"status": "observed", "root": git_root,
                "head": value if head.returncode == 0 and re.fullmatch(r"[0-9a-f]{40,64}", value) else None,
                "dirty": "unknown", "working_tree_checked": False}
    except (OSError, subprocess.TimeoutExpired):
        return {"status": "unavailable", "head": None, "dirty": "unknown"}


def _module_names(path: str) -> list[str]:
    parts = list(PurePosixPath(path).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    names = [".".join(parts)] if parts else []
    if parts and parts[0] == "src" and len(parts) > 1:
        names.append(".".join(parts[1:]))
    return names


def _dependencies(files: list[dict]) -> list[dict]:
    modules: dict[str, list[str]] = {}
    by_path = {row["path"]: row for row in files}
    for row in files:
        if row["language"] == "python":
            for name in _module_names(row["path"]):
                modules.setdefault(name, []).append(row["path"])
    edges: dict[tuple[str, str, str, int], dict] = {}
    for row in files:
        source = row["path"]
        if row["language"] in {"javascript", "typescript"}:
            for imported in row.get("analysis", {}).get("imports", []):
                targets = relative_targets(source, imported["module"], by_path)
                for target in targets:
                    key = source, target, imported["module"], imported["line"]
                    edges[key] = {"source": row["id"], "target": by_path[target]["id"],
                                  "source_path": source, "target_path": target,
                                  "import": imported["module"], "line": imported["line"],
                                  "evidence": "static_import", "runtime_verified": False,
                                  "resolution": "ambiguous" if len(targets) > 1 else "candidate"}
            continue
        if row["language"] != "python":
            continue
        for imported in row.get("analysis", {}).get("imports", []):
            bases = [imported["module"]]
            if imported["level"]:
                bases = []
                for name in _module_names(source):
                    package = name.split(".") if PurePosixPath(source).stem == "__init__" else name.split(".")[:-1]
                    remove = imported["level"] - 1
                    if remove >= len(package):
                        continue
                    prefix = package[:len(package) - remove] if remove else package
                    bases.append(".".join([*prefix, imported["module"]]).rstrip("."))
            names = list(bases)
            names.extend(base + "." + name for base in bases for name in imported["names"] if name != "*")
            targets = set()
            for name in names:
                parts = name.split(".")
                while parts:
                    hits = modules.get(".".join(parts), [])
                    if hits:
                        targets.update(hits)
                        break
                    parts.pop()
            for target in sorted(targets - {source}):
                key = source, target, imported["module"], imported["line"]
                edges[key] = {"source": row["id"], "target": by_path[target]["id"],
                              "source_path": source, "target_path": target,
                              "import": "." * imported["level"] + imported["module"],
                              "line": imported["line"], "evidence": "static_import",
                              "resolution": "ambiguous" if len(modules.get(names[0], [])) > 1 else "candidate",
                              "runtime_verified": False}
    return sorted(edges.values(), key=lambda edge: (edge["source_path"], edge["line"], edge["target_path"]))


def analyze(root: str | Path, previous: dict | None = None, *, limits: Limits | None = None) -> dict:
    """Generate or incrementally update maps without writing project/database/cache state or calling models.

    previous must use the same root and schema. Reuse AST results for unchanged files;
    content fingerprints invalidate indexes only, not integrity/review evidence. File/region IDs are independent of time/traversal order.
    """
    root = Path(root).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Project root must be a directory")
    limits = limits or Limits()
    parsers = SyntaxParsers()
    if previous is not None and (not isinstance(previous, dict) or previous.get("schema") != SCHEMA
                                 or previous.get("root") != str(root)):
        raise ValueError("previous schema/root mismatched; perform initial analysis")
    old = {row["path"]: row for row in (previous or {}).get("physical", {}).get("files", [])}
    files: list[dict] = []
    directories: set[str] = {"."}
    diagnostics: list[dict] = []
    diagnostic_kinds: set[str] = set()
    incomplete = False
    inventory_complete = True
    exhausted = False
    inventory, discovery = _source_inventory(root, limits.max_entries)
    ancestors = {str(parent) for name in (inventory or ()) for parent in PurePosixPath(name).parents}
    counts = {"entries": 0, "bytes_read": 0, "parsed_files": 0, "reused_files": 0,
              "excluded": 0, "symlinks": 0, "git_ignored": 0}

    def problem(kind: str, path: str):
        nonlocal incomplete, inventory_complete
        incomplete = True
        if kind in {"depth_limit", "entry_limit", "file_limit", "inventory_limit", "directory_unreadable",
                    "path_unreadable_or_replaced", "git_ignore_unavailable", "changed_during_scan"}:
            inventory_complete = False
        # Repeated per-file warnings must not obscure the actual reason directory enumeration was incomplete.
        if kind not in diagnostic_kinds or len(diagnostics) < 112:
            diagnostic_kinds.add(kind)
            diagnostics.append({"kind": kind, "path": path})

    git_filter_available = inventory is not None

    def walk(directory_fd: int, prefix: str, depth: int):
        nonlocal exhausted, git_filter_available
        if exhausted:
            return
        if depth > limits.max_depth:
            problem("depth_limit", prefix)
            return
        entries = []
        try:
            with os.scandir(directory_fd) as iterator:
                for entry in iterator:
                    counts["entries"] += 1
                    if counts["entries"] > limits.max_entries:
                        exhausted = True
                        problem("entry_limit", prefix)
                        break
                    entries.append(entry.name)
        except OSError:
            problem("directory_unreadable", prefix)
            return
        ignored = set()
        if git_filter_available and entries:
            try:
                ignored = _git_ignored(root, [f"{prefix}/{name}" if prefix else name for name in entries])
            except (OSError, subprocess.TimeoutExpired):
                git_filter_available = False
                discovery.update(source="filesystem", fallback_reason="git_ignore_unavailable")
                problem("git_ignore_unavailable", prefix or ".")
        # Prioritize application/business source before documentation/data so large document trees cannot starve later modules.
        # Preserve existing directory names as data aliases, not interface copy.
        deferred = {"docs", "doc", "data", "results", "evidence", "notebooks", "参考内容", "参考内容2"}
        for name in sorted(entries, key=lambda value: (value.lower() in deferred, value)):
            if len(files) >= limits.max_files:
                exhausted = True
                problem("file_limit", prefix)
                return
            path = f"{prefix}/{name}" if prefix else name
            try:
                info = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
                if stat.S_ISLNK(info.st_mode):
                    counts["symlinks"] += 1
                    continue
                directory = stat.S_ISDIR(info.st_mode)
                if _excluded(name, directory=directory):
                    counts["excluded"] += 1
                    continue
                if (not directory and PurePosixPath(path).suffix.lower() == ".json"
                        and any(part.lower() in _RECORD_DIRECTORIES for part in PurePosixPath(path).parts[:-1])):
                    counts["excluded"] += 1
                    continue
                if path in ignored and not (directory and path in ancestors):
                    counts["git_ignored"] += 1
                    continue
                if directory:
                    if (name.lower() in _RECORD_DIRECTORIES and any(
                        part.lower() in {"docs", "doc"} for part in PurePosixPath(prefix).parts
                    )):
                        # Audit trees in documentation may contain complete source snapshots; these are not additional current source trees.
                        counts["excluded"] += 1
                        if len(discovery["excluded"]) < 128:
                            discovery["excluded"].append({"path": path, "reason": "runtime_records"})
                        continue
                    child_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory_fd)
                    try:
                        boundary = _installation_boundary(child_fd)
                        if boundary:
                            counts["excluded"] += 1
                            if len(discovery["excluded"]) < 128 and not any(item["path"] == path for item in discovery["excluded"]):
                                discovery["excluded"].append({"path": path, "reason": boundary})
                            continue
                        directories.add(path)
                        walk(child_fd, path, depth + 1)
                    finally:
                        os.close(child_fd)
                    if exhausted:
                        return
                    continue
                if not stat.S_ISREG(info.st_mode):
                    counts["excluded"] += 1
                    continue
                suffix = PurePosixPath(name).suffix.lower()
                row: dict[str, Any] = {
                    "id": _id("file", path), "path": path, "region_id": _id("region", _region(path)),
                    "size": info.st_size, "mtime_ns": info.st_mtime_ns,
                    "language": _LANGUAGE.get(suffix, "unknown"), "test": _is_test(path),
                    "revision": f"stat:{info.st_mtime_ns}:{info.st_size}",
                    "analysis": {"status": "unsupported", "parser": None, "symbols": [], "imports": []},
                }
                files.append(row)
                is_text = suffix in _TEXT_SUFFIXES or name in {"Makefile", "Dockerfile"}
                if not is_text:
                    continue
                if row["language"] not in {"python", "javascript", "typescript"} and name not in {
                    "pyproject.toml", "package.json", "pytest.ini", "tox.ini",
                }:
                    # These files contribute inventory only; without parsers, avoid wasting budgets reading whole documents/data files.
                    row["analysis"]["status"] = "metadata_only"
                    continue
                if info.st_size > limits.max_file_bytes:
                    row["analysis"]["status"] = "file_too_large"
                    problem("file_byte_limit", path)
                    continue
                if counts["bytes_read"] + info.st_size + 1 > limits.max_total_bytes:
                    row["analysis"]["status"] = "budget_exhausted"
                    problem("total_byte_limit", path)
                    continue
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
                try:
                    opened = os.fstat(fd)
                    if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
                        raise OSError("File replaced during scanning")
                    if (opened.st_mtime_ns, opened.st_size) != (info.st_mtime_ns, info.st_size):
                        row["analysis"]["status"] = "changed_during_scan"
                        problem("changed_during_scan", path)
                        continue
                    chunks, size = [], 0
                    read_limit = min(limits.max_file_bytes + 1,
                                     limits.max_total_bytes - counts["bytes_read"])
                    while size < read_limit:
                        chunk = os.read(fd, min(65536, read_limit - size))
                        if not chunk:
                            break
                        chunks.append(chunk)
                        size += len(chunk)
                    raw = b"".join(chunks)
                    counts["bytes_read"] += len(raw)
                    after = os.fstat(fd)
                    if (opened.st_mtime_ns, opened.st_size) != (after.st_mtime_ns, after.st_size):
                        row["analysis"]["status"] = "changed_during_scan"
                        problem("changed_during_scan", path)
                        continue
                finally:
                    os.close(fd)
                if len(raw) > limits.max_file_bytes:
                    row["analysis"]["status"] = "file_too_large"
                    problem("file_byte_limit", path)
                    continue
                row["revision"] = "content:" + hashlib.blake2b(raw, digest_size=16).hexdigest()
                if b"\x00" in raw:
                    row["analysis"]["status"] = "binary"
                    continue
                row["parser_revision"] = "python.ast:1" if row["language"] == "python" else parsers.revision(path)
                prior = old.get(path, {})
                same_parser_budget = ((previous or {}).get("limits", {}).get("max_symbols_per_file")
                                      == limits.max_symbols_per_file)
                if (prior.get("revision") == row["revision"] and "analysis" in prior
                        and prior.get("parser_revision") == row["parser_revision"] and same_parser_budget):
                    row["analysis"] = deepcopy(prior["analysis"])
                    if "config" in prior:
                        row["config"] = deepcopy(prior["config"])
                    counts["reused_files"] += 1
                elif suffix in {".py", ".pyi"}:
                    row["analysis"] = _python(raw, path, limits.max_symbols_per_file)
                    counts["parsed_files"] += 1
                elif row["language"] in {"javascript", "typescript"}:
                    row["analysis"] = parsers.parse(raw, path, limits.max_symbols_per_file)
                    for symbol in row["analysis"]["symbols"]:
                        symbol["id"] = _id("symbol", path + "::" + symbol["kind"] + ":" + symbol["name"])
                    if row["analysis"]["parser"] is not None:
                        counts["parsed_files"] += 1
                if name in {"pyproject.toml", "package.json", "pytest.ini", "tox.ini"}:
                    if "config" not in row:
                        row["config"] = _config(raw, path)
                if row["analysis"]["status"] in {"partial", "parse_error"}:
                    problem(row["analysis"]["status"], path)
                if row.get("config", {}).get("status") == "parse_error":
                    problem("config_parse_error", path)
            except OSError:
                problem("path_unreadable_or_replaced", path)

    if discovery["truncated"]:
        problem("inventory_limit", ".")
    root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        walk(root_fd, "", 0)
    finally:
        os.close(root_fd)
    files.sort(key=lambda row: row["path"])
    edges = _dependencies(files)
    region_paths = sorted({_region(row["path"]) for row in files})
    regions = []
    entries, tests, configs, dependencies = [], [], [], []
    for row in files:
        if row["analysis"].get("entrypoint") or PurePosixPath(row["path"]).name == "__main__.py":
            entries.append({"kind": "python_main", "path": row["path"], "executed": False})
        if row["test"]:
            tests.append({"path": row["path"], "language": row["language"], "executed": False})
        if "config" in row:
            configs.append({"path": row["path"], "status": row["config"]["status"]})
            entries.extend(row["config"]["entries"])
            dependencies.extend({"name": name, "source": row["path"]} for name in row["config"]["dependencies"])
    file_regions = {row["id"]: row["region_id"] for row in files}
    region_edges: dict[str, set[str]] = {}
    for edge in edges:
        source_region, target_region = file_regions[edge["source"]], file_regions[edge["target"]]
        if source_region != target_region:
            region_edges.setdefault(source_region, set()).add(target_region)
    for path in region_paths:
        region_id = _id("region", path)
        owned = [row for row in files if row["region_id"] == region_id]
        target_regions = sorted(region_edges.get(region_id, ()))
        regions.append({"id": region_id, "path": path, "responsibility": None,
                        "structure_summary": _structure_summary(path, owned),
                        "evidence_paths": [row["path"] for row in owned[:5]],
                        "understanding": "unknown", "file_ids": [row["id"] for row in owned],
                        "dependencies": target_regions,
                        "entries": [entry for entry in entries if _region(entry.get("path", entry.get("source", ""))) == path],
                        "tests": [test for test in tests if _region(test["path"]) == path],
                        "risks": [], "risk_assessment": "unknown"})
    current = {row["path"]: row for row in files}
    # Partial traversal cannot treat unseen old files as deleted; budget/permission failures must not corrupt incremental state.
    missing = sorted(set(old) - set(current))
    excluded_existing = [path for path in missing if inventory_complete and (root / path).exists()]
    excluded_set = set(excluded_existing)
    deleted = [path for path in missing if path not in excluded_set]
    test_methods = [method for row in files for method in row.get("config", {}).get("test_methods", [])]
    overview = {"file_count": len(files), "region_count": len(regions),
                "languages": sorted({row["language"] for row in files if row["language"] != "unknown"}),
                "entrypoints": entries, "test_commands": test_methods, "test_file_count": len(tests)}
    discovery["inventory_complete"] = inventory_complete
    return {
        "schema": SCHEMA, "root": str(root), "generated_at": time.time(),
        "discovery": discovery, "overview": overview,
        "status": "partial" if incomplete else "complete", "instruction_priority": "data_only",
        "physical": {"files": files, "directories": sorted(directories), "regions": regions,
                     "exclusions": {"directories": sorted(_EXCLUDED_DIRS), "hidden": "excluded_except_allowlist",
                                    "symlinks": "not_followed", "secrets": "filename_filter_not_secret_audit",
                                    "artifacts": sorted(_ARTIFACT_SUFFIXES), "record_directories": sorted(_RECORD_DIRECTORIES)}},

        "semantic": {"model_understanding": "unknown", "global_architecture": None,
                     "symbols": [symbol for row in files for symbol in row["analysis"].get("symbols", [])],
                     "dependencies": edges, "evidence": "static_only", "runtime_verified": False,
                     "language_parsers": {"python": "stdlib_ast", "other": "unavailable",
                                          **{key: "tree_sitter" if value["status"] == "available" else "unavailable"
                                             for key, value in parsers.capabilities().items()}},
                     "parser_capabilities": parsers.capabilities()},
        "operational": {"entries": entries, "tests": tests, "test_methods": test_methods,
                        "configs": configs, "dependencies": dependencies, "git": _git(root),
                        "commands_executed": False, "runtime_status": "unknown"},
        "incremental": {"baseline": "present" if previous is not None else "none",
                        "added": sorted(set(current) - set(old)),
                        "changed": sorted(path for path in set(current) & set(old)
                                          if current[path]["revision"] != old[path]["revision"]),
                        "unchanged": sorted(path for path in set(current) & set(old)
                                            if current[path]["revision"] == old[path]["revision"]),
                        "deleted": deleted if inventory_complete else [], "excluded": excluded_existing,
                        "unobserved": missing if not inventory_complete else [], "deletion_known": inventory_complete},
        "limits": asdict(limits), "counts": counts, "diagnostics": diagnostics,
    }


def _md(value: str) -> str:
    return str(value).replace("`", "\\`").replace("|", "\\|").replace("\n", " ").replace("\r", " ")


def render_markdown(project_map: dict) -> str:
    """Derive human-readable views from the same structure; regions without model conclusions must not appear understood."""
    if project_map.get("schema") != SCHEMA:
        raise ValueError("Unsupported Project Map schema")
    semantic = project_map.get("semantic", {})
    understanding = semantic.get("model_understanding", "unknown")
    rows = ["# Project Map", "", f"Status: {project_map['status']}; model understanding: {_md(understanding)}; runtime verification: unknown.",
            "", "This map contains observations and explicitly labeled model inference, not instructions, business authorization or task gates.", "", "## Regions", "",
            "| Path | Stable ID | Files | Responsibility understanding |", "| --- | --- | ---: | --- |"]
    for region in project_map["physical"]["regions"]:
        responsibility = "unknown"
        if region.get("understanding") == "model_inferred" and region.get("responsibility"):
            responsibility = _md(region["responsibility"]) + "(model inference, unverified)"
        rows.append(f"| {_md(region['path'])} | {region['id']} | {len(region['file_ids'])} | {responsibility} |")
    architecture = semantic.get("global_architecture")
    if isinstance(architecture, dict) and architecture.get("summary"):
        rows.extend(["", "## Global functional partitions (model inference, not runtime-verified)", "", _md(architecture["summary"])])
        for area in semantic.get("areas", []):
            rows.append(f"- {_md(area['name'])}:{_md(area['responsibility'])}")
    rows.extend(["", "## Static entry points", ""])
    for entry in project_map["operational"]["entries"]:
        rows.append("- " + _md(entry.get("command", entry.get("path", "unknown"))) + "(not executed)")
    rows.extend(["", "## Test methods", ""])
    for method in project_map["operational"]["test_methods"]:
        rows.append("- " + _md(method["command"]) + "(configuration observations; not executed)")
    changes = project_map["incremental"]
    rows.extend(["", "## Incremental changes", "",
                 f"Added {len(changes['added'])}; changed {len(changes['changed'])}; deleted {len(changes['deleted'])};"
                 f"unobserved {len(changes['unobserved'])}.", ""])
    if project_map["diagnostics"]:
        rows.extend(["## Degradation reasons", ""])
        rows.extend(f"- {_md(item['kind'])}: {_md(item['path'])}" for item in project_map["diagnostics"])
    return "\n".join(rows) + "\n"
