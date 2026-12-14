#!/usr/bin/env python3
"""Offline public-source candidate/Git-history checks; report locations without matched secrets."""
from __future__ import annotations

import argparse
from collections import defaultdict
import io
import json
from pathlib import Path, PurePosixPath
import re
import subprocess


MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_HISTORY_BYTES = 64 * 1024 * 1024
PATTERNS = {
    "private_key": re.compile(rb"-----BEGIN (?:RSA |EC |DSA |OPENSSH )?PRIVATE KEY-----"),
    "github_token": re.compile(rb"\b(?:gh[pousr]_[A-Za-z0-9]{30,255}|github_pat_[A-Za-z0-9_]{50,255})\b"),
    "provider_key": re.compile(rb"\b(?:sk-(?:ant-api\d{2}-)?[A-Za-z0-9_-]{30,255}|AIza[A-Za-z0-9_-]{35})\b"),
    "aws_access_key": re.compile(rb"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    "url_credentials": re.compile(rb"https?://[^\s/:@]{1,80}:[^\s/@]{3,120}@[^\s/\"'<>]+"),
}
# Exempt explicit local synthetic URLs only, never all tests or any key pattern.
SYNTHETIC_URLS = {
    b"http://" + b"fake-user:fake-pass@127.0.0.1:1",
    b"http://" + b"user:secret@127.0.0.1:8000",
    b"http://" + b"user:pass@localhost",
}
PRIVATE_DIRS = {".agentos", ".praxismesh", ".state", ".deployment", ".llm_gateway", ".omc", ".migration", ".local", ".venv", "node_modules"}
PRIVATE_NAMES = {"credentials.json", "accounts.json", "auth.json", "token.json", "config.local.toml", "settings.local.json"}
PRIVATE_SUFFIXES = {".pem", ".key", ".p12", ".pfx", ".db", ".sqlite", ".sqlite3", ".log"}


def git(root: Path, *args: str, data: bytes | None = None) -> bytes:
    result = subprocess.run(["git", "-C", str(root), *args], input=data, capture_output=True)
    if result.returncode:
        # Git stderr may contain remote credentials/paths; never dump it unfiltered into public logs.
        raise ValueError(f"Git operation failed: {args[0]}; exit code {result.returncode}")
    return result.stdout


def path_findings(path: str, origin: str) -> list[dict]:
    parts = PurePosixPath(path).parts
    name = parts[-1] if parts else ""
    private = (
        bool(PRIVATE_DIRS.intersection(parts))
        or name in PRIVATE_NAMES
        or name.startswith("client_secret") and name.endswith(".json")
        or name.startswith(("providers.live.", "providers.candidate."))
        or name == ".env" or name.startswith(".env.") and name not in {".env.example", ".env.sample", ".env.template"}
        or PurePosixPath(path).suffix.lower() in PRIVATE_SUFFIXES
    )
    unsafe = any(ord(char) < 32 or ord(char) == 127 for char in path) or ".." in parts or PurePosixPath(path).is_absolute()
    if private or unsafe:
        return [{"path": path, "origin": origin, "rule": "private_path" if private else "unsafe_path"}]
    return []


def content_findings(path: str, content: bytes, origin: str) -> list[dict]:
    findings = []
    for rule, pattern in PATTERNS.items():
        for match in pattern.finditer(content):
            if rule == "url_credentials" and path.startswith(("tests/", "llm_gateway/tests/")) and match.group() in SYNTHETIC_URLS:
                continue
            findings.append({"path": path, "origin": origin, "line": content.count(b"\n", 0, match.start()) + 1, "rule": rule})
    return findings


def check(root: Path, *, history: bool = False) -> dict:
    root = root.resolve()
    actual = Path(git(root, "rev-parse", "--show-toplevel").decode().strip()).resolve()
    if actual != root:
        raise ValueError("Specify the repository root; public scope is not inferred from subdirectories")
    findings = []
    paths = set(filter(None, git(root, "ls-files", "--cached", "--others", "--exclude-standard", "-z").decode().split("\0")))
    worktree_files = 0
    for path in sorted(paths):
        findings.extend(path_findings(path, "worktree"))
        location = root / path
        # Intermediate symlinks must not bring installation instances into publication scope.
        if any(parent.is_symlink() for parent in [location, *location.parents] if parent != root and root in parent.parents):
            findings.append({"path": path, "origin": "worktree", "rule": "symlink"})
            continue
        if not location.exists():
            continue  # Deleted worktree files are checked separately through --history.
        if not location.is_file():
            findings.append({"path": path, "origin": "worktree", "rule": "not_regular_file"})
            continue
        if location.stat().st_size > MAX_FILE_BYTES:
            findings.append({"path": path, "origin": "worktree", "rule": "file_exceeds_scan_budget"})
            continue
        findings.extend(content_findings(path, location.read_bytes(), "worktree"))
        worktree_files += 1

    commits = []
    objects = defaultdict(set)
    if history:
        if git(root, "rev-parse", "--is-shallow-repository").strip() == b"true":
            raise ValueError("Shallow clones cannot establish complete history coverage; run --history in a full clone")
        commits = git(root, "rev-list", "--all").decode().splitlines()
        for commit in commits:
            for entry in git(root, "ls-tree", "-r", "-z", "--full-tree", commit).split(b"\0"):
                if not entry:
                    continue
                header, raw_path = entry.split(b"\t", 1)
                mode, kind, oid = header.decode().split()
                path = raw_path.decode()
                findings.extend(path_findings(path, "history"))
                if mode == "120000" or kind != "blob":
                    findings.append({"path": path, "origin": "history", "rule": "symlink" if mode == "120000" else "external_gitlink"})
                    continue
                objects[oid].add(path)
        if objects:
            request = "".join(oid + "\n" for oid in objects).encode()
            sizes = git(root, "cat-file", "--batch-check=%(objectname) %(objectsize)", data=request).decode().splitlines()
            total = sum(int(line.split()[1]) for line in sizes)
            oversized = {line.split()[0] for line in sizes if int(line.split()[1]) > MAX_FILE_BYTES}
            if total > MAX_HISTORY_BYTES:
                raise ValueError("Git history exceeds this bounded scan budget; unchecked, not passed")
            for oid in oversized:
                for path in objects[oid]:
                    findings.append({"path": path, "origin": "history", "rule": "file_exceeds_scan_budget", "object": oid})
            selected = [oid for oid in objects if oid not in oversized]
            if selected:
                stream = io.BytesIO(git(root, "cat-file", "--batch", data="".join(oid + "\n" for oid in selected).encode()))
                for expected in selected:
                    oid, kind, length = stream.readline().decode().split()
                    if oid != expected or kind != "blob":
                        raise ValueError("Git object output mismatched the request; scan incomplete")
                    content = stream.read(int(length))
                    if len(content) != int(length) or stream.read(1) != b"\n":
                        raise ValueError("Git object read incomplete; scan incomplete")
                    for path in sorted(objects[oid]):
                        findings.extend({**item, "object": oid} for item in content_findings(path, content, "history"))
    # A historical path may occur in several commits; avoid duplicate locations without hiding matches in distinct objects.
    unique = {json.dumps(item, sort_keys=True): item for item in findings}
    return {
        "status": "blocked" if unique else "passed",
        "worktree_files": worktree_files,
        "history_checked": history,
        "history_commits": len(commits),
        "history_blobs": len(objects),
        "findings": list(unique.values()),
        "limits": ["Checks listed key patterns/private paths only, not exhaustive secret detection or license review", "Does not scan ignored local files, execute source, access networks, commit or upload content"],
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--history", action="store_true", help="Check all history reachable from local refs; shallow clones are rejected")
    args = parser.parse_args(argv)
    try:
        result = check(args.root, history=args.history)
    except (OSError, UnicodeError, ValueError) as exc:
        print(json.dumps({"status": "error", "error": type(exc).__name__, "message": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
