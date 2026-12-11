"""官方 Git 能力：只读状态、统一触发器与验收后的隔离成果快照。"""
from __future__ import annotations

import difflib
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import signal
import stat
import subprocess
import tempfile


class GitError(ValueError):
    """Git 失败不是 Task 成功或原生运行成功的证明。"""

    def __init__(self, message, *, operation=None, exit_code=None, code="git_error"):
        super().__init__(message)
        self.operation, self.exit_code, self.code = operation, exit_code, code


class GitIntegration:
    def __init__(self, platform, workspace_id):
        self.platform, self.workspace_id = platform, workspace_id
        self.root = Path(platform.workspaces.get(workspace_id).root)

    def _git(self, *args, data=None, index=None, allowed=(0,)):
        executable = shutil.which("git")
        if executable is None:
            raise GitError("需要宿主已安装的 Git；平台不会下载或配置 Git", code="git_unavailable")
        # 不继承把操作重定向到其他仓库/索引的环境；保留 Git 自己的身份与安全目录检查。
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env.update(GIT_TERMINAL_PROMPT="0", GIT_LITERAL_PATHSPECS="1", GIT_NO_LAZY_FETCH="1")
        if index is not None:
            env["GIT_INDEX_FILE"] = str(index)
        readonly_config = []
        if args[0] == "status":
            # status 刷新内容比较也可能调用 clean/process；只读界面不得触发它们。
            names = self._git("config", "--name-only", "--get-regexp",
                              r"^filter\..*\.(clean|smudge|process|required)$", allowed=(0, 1)).decode("utf-8", "replace").splitlines()
            drivers = set()
            for name in names:
                if not re.fullmatch(r"filter\.[A-Za-z0-9_./-]+\.(clean|smudge|process|required)", name):
                    raise GitError("过滤器名称无法安全屏蔽；不自动执行仓库过滤器")
                drivers.add(name.rsplit(".", 1)[0])
            if len(drivers) > 128:
                raise GitError("仓库过滤器超过只读状态预算")
            for driver in sorted(drivers):
                for operation in ("clean", "smudge", "process", "required"):
                    readonly_config += ["-c", driver + "." + operation + "=" + ("false" if operation == "required" else "")]
        try:
            with subprocess.Popen(
                [executable, "--no-optional-locks", "-c", "core.fsmonitor=false", "-c", "user.useConfigOnly=true",
                 "-c", "protocol.allow=never", *readonly_config, "-C", str(self.root), *args],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
                start_new_session=True,
            ) as process:
                try:
                    stdout, stderr = process.communicate(data, timeout=10)
                finally:
                    # 只清理本次持有的新进程组，避免超时的原生 ref hook 留下后代。
                    if os.name == "posix":
                        try:
                            os.killpg(process.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                    elif process.poll() is None:
                        process.kill()
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise GitError(f"Git 未完成（{type(exc).__name__}）；不自动重试", operation=args[0]) from exc
        if process.returncode not in allowed:
            # 原生 stderr 仅返回当前调用者，不写入公共 Events。
            detail = stderr[:2048].decode("utf-8", "replace").strip()
            raise GitError(f"Git {args[0]} 失败（exit {process.returncode}）：{detail}",
                           operation=args[0], exit_code=process.returncode)
        if len(stdout) > 1024 * 1024:
            raise GitError("Git 元数据输出超过 1 MiB；请缩小仓库范围", operation=args[0])
        return stdout

    def _repository(self):
        workspace = self.platform.workspaces.get(self.workspace_id)
        if workspace.status == "recycled":
            raise GitError("工作空间已回收；请先显式重新接入")
        if not (self.root / ".git").exists():
            raise GitError("工作空间没有独立 Git 仓库；不会初始化或操作父仓库", code="not_repository")
        top = Path(os.fsdecode(self._git("rev-parse", "--show-toplevel").rstrip(b"\n"))).resolve()
        if top != self.root.resolve():
            raise GitError("工作空间不是独立 Git 根；不能隐式操作父仓库")
        return self._git("rev-parse", "--verify", "--quiet", "HEAD", allowed=(0, 1)).decode().strip() or None

    def status(self):
        try:
            head = self._repository()
            branch = os.fsdecode(self._git("symbolic-ref", "--quiet", "HEAD", allowed=(0, 1)).strip()) or None
            # 不遍历未跟踪目录；缺失观测不得冒充全仓 clean。
            raw = self._git("status", "--porcelain=v1", "-z", "--untracked-files=no")
        except GitError as exc:
            return {"workspace_id": self.workspace_id, "available": False, "head": None, "branch": None,
                    "tracked_changes": None, "tracked_clean": None, "untracked": "not_enumerated",
                    "error": {"type": type(exc).__name__, "code": exc.code, "message": str(exc)}, "truncated": False}
        records, changes = raw.split(b"\0"), []
        i = 0
        while i < len(records) and records[i]:
            record = records[i]
            change = {"status": record[:2].decode("ascii"), "path": os.fsdecode(record[3:])}
            if b"R" in record[:2] or b"C" in record[:2]:
                i += 1
                change["original_path"] = os.fsdecode(records[i])
            changes.append(change)
            i += 1
        return {"workspace_id": self.workspace_id, "available": True, "head": head, "branch": branch,
                "truncated": False, "tracked_changes": changes, "tracked_clean": not changes, "untracked": "not_enumerated",
                "filter_policy": "external_filters_disabled"}

    def diff(self, path):
        """工作树原始字节对 HEAD 的只读预览；不执行 diff/textconv/clean 外部程序。"""
        if os.name != "posix":
            raise GitError("安全差异预览需要 POSIX dir_fd/O_NOFOLLOW")
        base = self._repository()
        entries = self._entries([path], base)
        result = {"workspace_id": self.workspace_id, "path": path, "base": base,
                  "comparison": "raw_worktree_vs_head", "instruction_priority": "data_only",
                  "truncated": False, "binary": False}
        if not entries:
            return result | {"status": "unchanged", "patch": ""}
        entry = entries[0]
        before, before_mode = b"", None
        metadata = self._git("ls-tree", "-z", base, "--", path) if base else b""
        if metadata:
            fields = metadata.split(b"\t", 1)[0].split(b" ")
            before_mode, oid = fields[0].decode(), fields[2].decode()
            if int(self._git("cat-file", "-s", oid)) > 1024 * 1024:
                raise GitError("基线文件超过 1 MiB，不读取或截断后展示")
            before = self._git("cat-file", "blob", oid)
        after = entry["data"] or b""
        if len(after) > 1024 * 1024:
            raise GitError("工作文件超过 1 MiB，不截断后展示")
        if b"-----BEGIN " in before and b"PRIVATE KEY-----" in before:
            raise GitError("基线含私钥标记，不在差异预览中展示")
        result.update(status="deleted" if entry["action"] == "delete" else "added" if not metadata else "modified",
                      before_mode=before_mode, after_mode=entry["mode"],
                      before_bytes=len(before), after_bytes=len(after))
        try:
            if b"\x00" in before or b"\x00" in after:
                raise UnicodeError("binary")
            left, right = before.decode("utf-8").splitlines(keepends=True), after.decode("utf-8").splitlines(keepends=True)
        except UnicodeError:
            return result | {"binary": True, "patch": None}
        if len(left) + len(right) > 4000:
            return result | {"truncated": True, "reason": "line_budget", "patch": None}
        patch, size = [], 0
        for line in difflib.unified_diff(left, right,
                                        fromfile="a/" + path if metadata else "/dev/null",
                                        tofile="b/" + path if entry["data"] is not None else "/dev/null"):
            if not line.endswith("\n"):
                line += "\n\\ No newline at end of file\n"
            size += len(line.encode("utf-8"))
            if size > 64 * 1024:
                result.update(truncated=True, reason="output_budget")
                break
            patch.append(line)
        return result | {"patch": "".join(patch)}

    def trigger(self, job_id):
        """把当前实际 HEAD 交给同一个 AutomationService；不启动另一套 watcher。"""
        head = self._repository()
        service = self.platform.automation()
        job = service.job(job_id)
        if job["workspace_id"] != self.workspace_id:
            raise PermissionError("Git job 不属于此工作空间")
        if head is None:
            raise GitError("尚无 HEAD，不能伪造 Git change_id")
        return service.git_changed(job_id, change_id=head)

    def _entries(self, paths, base):
        if not isinstance(paths, (list, tuple)) or not 1 <= len(paths) <= 100:
            raise GitError("须显式选择 1–100 个工作空间相对文件，不接受目录或全仓暂存")
        entries, total, seen = [], 0, set()
        for name in paths:
            if not isinstance(name, str) or not name or "\x00" in name or "\\" in name:
                raise GitError("文件须为有效的相对 POSIX 路径")
            path = PurePosixPath(name)
            if path.is_absolute() or any(p in {".", "..", ""} for p in name.split("/")) or name in seen:
                raise GitError("拒绝绝对路径、重复路径与路径穿越")
            seen.add(name)
            private = {".git", ".agentos", ".praxismesh", ".migration", "secrets", "credentials", "credentials.json",
                       "settings.local.json", "id_rsa", "id_ed25519", "providers.live.yaml"}
            if (any(p.lower() in private or (p.lower().startswith(".env") and p != ".env.example") for p in path.parts)
                    or path.suffix.lower() in {".pem", ".key", ".p12", ".pfx", ".db", ".sqlite", ".sqlite3"}):
                raise GitError("所选路径可能包含凭据、私有状态或数据库；不会自动存入 Git")
            old = self._git("ls-tree", "-z", base, "--", name) if base else b""
            old_mode, old_oid = None, None
            if old:
                metadata, _ = old.rstrip(b"\0").split(b"\t", 1)
                mode, kind, oid = metadata.split(b" ")
                if kind != b"blob":
                    raise GitError("只支持普通文件，不接受目录或 submodule")
                old_mode, old_oid = mode.decode(), oid.decode()
            # 用 dir_fd/O_NOFOLLOW 逐级访问；不能沿项目中的链接读取外部文件。
            fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                try:
                    for part in path.parts[:-1]:
                        child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                        os.close(fd)
                        fd = child
                    source = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
                except FileNotFoundError:
                    if old_oid is None:
                        raise GitError("所选文件不存在，且 HEAD 未跟踪该文件") from None
                    entries.append({"path": name, "action": "delete", "data": None, "mode": None, "oid": None})
                    continue
                with os.fdopen(source, "rb") as stream:
                    info = os.fstat(stream.fileno())
                    if not stat.S_ISREG(info.st_mode):
                        raise GitError("只允许普通文件，不读取链接、设备或 FIFO")
                    body = stream.read(2 * 1024 * 1024 + 1)
            finally:
                os.close(fd)
            total += len(body)
            if len(body) > 2 * 1024 * 1024 or total > 8 * 1024 * 1024:
                raise GitError("单文件上限 2 MiB，总成果上限 8 MiB；不截断后提交")
            if b"-----BEGIN " in body and b"PRIVATE KEY-----" in body:
                raise GitError("成果含私钥标记，不会自动存入 Git")
            mode = "100755" if info.st_mode & stat.S_IXUSR else "100644"
            oid = self._git("hash-object", "--no-filters", "--stdin", data=body).decode().strip()
            if (mode, oid) != (old_mode, old_oid):
                entries.append({"path": name, "action": "write", "data": body, "mode": mode, "oid": oid})
        return entries

    def snapshot(self, task_id, paths, *, apply=False):
        """默认预览；实际写入只创建 refs/praxismesh/tasks/<id>，不提交当前分支。"""
        if type(apply) is not bool:
            raise GitError("apply 必须为明确 bool")
        if os.name != "posix":
            raise GitError("安全成果快照需要 POSIX dir_fd/O_NOFOLLOW；不会静默降级路径保护")
        task = self.platform.tasks.get(task_id)
        if task.workspace_id != self.workspace_id:
            raise PermissionError("Task 不属于此工作空间")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", task.id):
            raise GitError("Task 标识不适合生成隔离 Git ref")
        if apply and task.status not in {"succeeded", "done"}:
            raise GitError("Auto Git 仅接受已实际验收的 Task；exit 0 或 awaiting_acceptance 不足以提交")
        base = self._repository()
        entries = self._entries(paths, base)
        ref = f"refs/praxismesh/tasks/{task.id}"
        old = self._git("rev-parse", "--verify", "--quiet", ref, allowed=(0, 1)).decode().strip() or None
        result = {"workspace_id": self.workspace_id, "task_id": task.id, "base": base, "ref": ref,
                  "commit": old, "dry_run": not apply,
                  "changes": [{"path": e["path"], "action": e["action"]} for e in entries],
                  "branch_changed": False, "index_changed": False, "pushed": False}
        if not apply:
            return result | {"status": "preview", "accepted": task.status in {"succeeded", "done"}}
        if not entries and old is None:
            return result | {"status": "no_changes"}
        published, ref_attempted = None, False
        self._event("git.snapshot_started", task.id, {"ref": ref, "base": base})
        try:
            with tempfile.TemporaryDirectory(prefix="praxismesh-git-") as directory:
                index = Path(directory) / "index"
                self._git("read-tree", *([base] if base else ["--empty"]), index=index)
                for entry in entries:
                    if entry["action"] == "delete":
                        self._git("update-index", "--force-remove", "--", entry["path"], index=index)
                    else:
                        self._git("hash-object", "-w", "--no-filters", "--stdin", data=entry["data"])
                        self._git("update-index", "--add", "--cacheinfo", entry["mode"], entry["oid"], entry["path"], index=index)
                tree = self._git("write-tree", index=index).decode().strip()
            if old:
                prior = self._git("show", "-s", "--format=%T%n%P", old).decode().splitlines()
                if prior == [tree, base or ""]:
                    self._event("git.snapshot_reused", task.id, {"ref": ref, "commit": old, "base": base})
                    return result | {"status": "existing"}
                raise GitError("该 Task 已有不同成果快照；不会覆盖，请创建新任务")
            commit = self._git("commit-tree", tree, *(["-p", base] if base else []),
                               data=f"Snapshot task {task.id}\n".encode()).decode().strip()
            if self._repository() != base:
                raise GitError("HEAD 在存档期间变化；不发布基于旧 HEAD 的快照")
            ref_attempted = True
            self._git("update-ref", ref, commit, "0" * len(commit))
            published = commit
            self._event("git.snapshot_created", task.id, {"ref": ref, "commit": commit, "base": base})
            return result | {"status": "created", "commit": commit}
        except BaseException as exc:
            record_error = None
            try:
                self._event("git.snapshot_failed", task.id,
                            {"error_type": type(exc).__name__, "ref": ref, "published_commit": published,
                             "operation": getattr(exc, "operation", None), "exit_code": getattr(exc, "exit_code", None),
                             "ref_publication": "created" if published else "unknown" if ref_attempted else "not_attempted",
                             "git_objects_may_exist": True, "automatic_retry": False})
            except Exception as failure:
                # 数据库满/关闭时第二次写入也可能失败；不能遮蔽已发布的 Git 事实。
                record_error = failure
            note = f"；失败事件也未保存（{type(record_error).__name__}）" if record_error else ""
            if published is not None:
                raise GitError(f"快照 ref 已创建（{published}），但平台记录失败；先检查该 ref，不要盲目重试" + note) from exc
            if ref_attempted:
                raise GitError("Git ref 写入未获完整确认；先检查该 ref，不自动重试：" + str(exc) + note) from exc
            if record_error:
                raise GitError("Git 存档失败：" + str(exc) + note) from exc
            raise

    def _event(self, kind, task_id, payload):
        with self.platform.store.transaction() as db:
            self.platform.store.emit(db, kind, workspace_id=self.workspace_id, task_id=task_id, payload=payload)
