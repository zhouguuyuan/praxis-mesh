#!/usr/bin/env python3
"""宿主冻结 argv 的离线验证入口；不执行模型返回的命令。"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
from pathlib import Path
import resource
import signal
import subprocess
import sys
import time

HOME = Path.home()
CONFIG = Path(os.environ.get('MACH_GIT_CONFIG', HOME / '.config/machinepilot/git'))
STATE = Path(os.environ.get('MACH_GIT_STATE', HOME / '.local/state/machinepilot/git'))


def git(cwd, *args):
    result = subprocess.run(["git", "-c", "core.fsmonitor=false", "-C", str(cwd), *args],
                            capture_output=True, timeout=20, check=True)
    return result.stdout


def check_scope(cwd, base_ref, allowed):
    if not allowed:
        raise ValueError("未配置发布允许路径")
    paths = git(cwd, "diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--name-only", "-z", base_ref).decode().split("\0")
    protected = {"CLAUDE.md", "AGENTS.md", ".env", "credentials.json", "instance.json", "CODEOWNERS"}
    for name in filter(None, paths):
        parts = Path(name).parts
        if (any(part in protected or part.startswith(".env.") for part in parts)
                or parts[0] in (".github", ".claude", ".githooks", "deploy", "storage")
                or any(part in ("migrations", ".ssh") for part in parts)
                or not any(fnmatch.fnmatchcase(name, pattern) for pattern in allowed)):
            raise ValueError(f"发布路径需要人工处理：{name}")
    return list(filter(None, paths))


def sandbox_argv(cwd, argv, readonly_mounts=()):
    cwd = Path(cwd).resolve(strict=True)
    command = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--clearenv"]
    for path in ("/usr", "/bin", "/sbin", "/lib", "/lib64", "/etc/ld.so.cache", "/etc/ssl"):
        if Path(path).exists():
            command.extend(["--ro-bind", path, path])
    command.extend(["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--dir", "/tmp/home",
                    "--bind", str(cwd), "/workspace", "--chdir", "/workspace"])
    controls = cwd / ".git"
    if controls.exists():
        command.extend(["--ro-bind", str(controls), "/workspace/.git"])
    private = [HOME / p for p in (".ssh", ".aws", ".claude", ".config", ".local/share/keyrings")]
    for mount in readonly_mounts:
        source = Path(mount["source"]).resolve(strict=True)
        target = Path(mount["target"])
        if (not target.is_absolute() or ".." in target.parts
                or not (str(target) == "/workspace/.venv" or target.is_relative_to("/opt/deps"))
                or any(source.is_relative_to(p) or p.is_relative_to(source) for p in private)):
            raise ValueError("只读依赖挂载不能覆盖沙箱边界或包含宿主私有目录")
        command.extend(["--ro-bind", str(source), str(target)])
    command.extend(["--setenv", "HOME", "/tmp/home", "--setenv", "PATH", "/usr/bin:/bin",
                    "--setenv", "LANG", "C.UTF-8", "--setenv", "PYTHONDONTWRITEBYTECODE", "1",
                    "--setenv", "PYTHONNOUSERSITE", "1", "--", *argv])
    return command


def limits():
    resource.setrlimit(resource.RLIMIT_FSIZE, (5 * 1024**2, 5 * 1024**2))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def run(cwd, specification, log_dir, *, owned_root):
    cwd, owned_root = Path(cwd).resolve(strict=True), Path(owned_root).resolve(strict=True)
    if cwd == owned_root or not cwd.is_relative_to(owned_root):
        raise ValueError("验证只允许在当前仓库的 owned 发布 worktree 内执行")
    commands = specification.get("commands")
    if not isinstance(commands, list) or not commands:
        raise ValueError("未冻结验证 argv，不能发布")
    timeout = specification.get("timeout_seconds", 180)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 600:
        raise ValueError("验证超时必须在 1 至 600 秒内")
    before_head = git(cwd, "rev-parse", "HEAD")
    before_diff = git(cwd, "diff", "--no-ext-diff", "--no-textconv", "--binary", "HEAD")
    log_dir = Path(log_dir)
    log_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    logs = []
    deadline = time.monotonic() + timeout
    for index, item in enumerate(commands):
        argv = item.get("argv")
        targets = item.get("test_files", [])
        if not isinstance(argv, list) or not argv or any(not isinstance(x, str) or not x for x in argv):
            raise ValueError("验证命令必须是非空 argv 数组")
        if Path(argv[0]).name in ("sh", "bash", "zsh", "fish"):
            raise ValueError("验证入口不接受 shell 字符串")
        if not isinstance(targets, list) or len(targets) > 3:
            raise ValueError("每批测试必须至多 3 个文件")
        is_test = any(Path(x).name in ("pytest", "py.test") for x in argv) or ("--test" in argv)
        if is_test and not targets:
            raise ValueError("测试命令必须显式列出 test_files，不能整仓扫描")
        if any(x.startswith("-n") or x.startswith("--numprocesses") for x in argv):
            raise ValueError("不允许测试并行 worker")
        if is_test:
            marker = next(i for i, value in enumerate(argv) if Path(value).name in ("pytest", "py.test") or value == "--test")
            consume_value = False
            for value in argv[marker + 1:]:
                if consume_value:
                    consume_value = False
                elif value in ("-k", "-m"):
                    consume_value = True
                elif not value.startswith("-"):
                    raise ValueError("测试目标只能来自 test_files，不能在 argv 另加目录")
        for name in targets:
            if not isinstance(name, str) or not (cwd / name.split("::", 1)[0]).resolve().is_relative_to(cwd):
                raise ValueError("测试路径越过当前 worktree")
            if not (cwd / name.split("::", 1)[0]).is_file():
                raise ValueError("test_files 必须是实际文件")
        path = log_dir / (time.strftime("%Y-%m-%d-%H%M%S") + f"-verify-{time.time_ns()}-{index}.log")
        logs.append(str(path))
        with path.open("wb") as output:
            process = subprocess.Popen(sandbox_argv(cwd, [*argv, *targets], specification.get("readonly_mounts", [])),
                stdout=output, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}, start_new_session=True, preexec_fn=limits)
            try:
                code = process.wait(timeout=max(0.01, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
                return {"ok": False, "reason": "timeout", "logs": logs}
        if code != 0:
            return {"ok": False, "reason": "validation_failed", "returncode": code, "logs": logs}
    if git(cwd, "rev-parse", "HEAD") != before_head or git(cwd, "diff", "--no-ext-diff", "--no-textconv", "--binary", "HEAD") != before_diff:
        return {"ok": False, "reason": "candidate_changed", "logs": logs}
    return {"ok": True, "head": before_head.decode().strip(), "logs": logs}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--worktree", type=Path, default=Path.cwd())
    parser.add_argument("--base")
    args = parser.parse_args()
    policies = json.loads((CONFIG / "policy.json").read_text())["repositories"]
    policy = next((p for p in policies if p["id"] == args.repo), None)
    if policy is None or policy["mode"] != "maintain":
        raise ValueError("仓库未明确启用维护策略")
    paths = check_scope(args.worktree, args.base or "origin/" + policy["base_branch"], policy["allowed_paths"])
    if not paths:
        raise ValueError("候选没有真实修改，不发布空变更")
    result = run(args.worktree, policy["validation"], STATE / "logs" / args.repo,
                 owned_root=STATE / "publish/worktrees" / args.repo)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"宿主验证未完成：{error}", file=sys.stderr)
        raise SystemExit(1)
