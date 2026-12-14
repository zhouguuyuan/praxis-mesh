"""Official Git capabilities: read-only status, shared triggers and isolated deliverable snapshots after acceptance."""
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
    """Git failure proves neither Task success nor native-run success."""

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
            raise GitError("Host-installed Git is required; the platform does not download or configure Git", code="git_unavailable")
        # Remove environment redirection to other repositories/indexes; retain Git identity and safe-directory checks.
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env.update(GIT_TERMINAL_PROMPT="0", GIT_LITERAL_PATHSPECS="1", GIT_NO_LAZY_FETCH="1")
        if index is not None:
            env["GIT_INDEX_FILE"] = str(index)
        readonly_config = []
        if args[0] == "status":
            # Even status comparisons may invoke clean/process filters; read-only views must never trigger them.
            names = self._git("config", "--name-only", "--get-regexp",
                              r"^filter\..*\.(clean|smudge|process|required)$", allowed=(0, 1)).decode("utf-8", "replace").splitlines()
            drivers = set()
            for name in names:
                if not re.fullmatch(r"filter\.[A-Za-z0-9_./-]+\.(clean|smudge|process|required)", name):
                    raise GitError("Filter name cannot be safely disabled; repository filters will not execute automatically")
                drivers.add(name.rsplit(".", 1)[0])
            if len(drivers) > 128:
                raise GitError("Repository filters exceed the read-only status budget")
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
                    # Reclaim only this call’s new process group so timed-out native ref hooks cannot leave descendants.
                    if os.name == "posix":
                        try:
                            os.killpg(process.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                    elif process.poll() is None:
                        process.kill()
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise GitError(f"Git did not complete ({type(exc).__name__}); no automatic retry", operation=args[0]) from exc
        if process.returncode not in allowed:
            # Return native stderr only to the current caller, never public Events.
            detail = stderr[:2048].decode("utf-8", "replace").strip()
            raise GitError(f"Git {args[0]} failed (exit {process.returncode}):{detail}",
                           operation=args[0], exit_code=process.returncode)
        if len(stdout) > 1024 * 1024:
            raise GitError("Git metadata exceeds 1 MiB; narrow repository scope", operation=args[0])
        return stdout

    def _repository(self):
        workspace = self.platform.workspaces.get(self.workspace_id)
        if workspace.status == "recycled":
            raise GitError("Workspace was reclaimed; explicitly reconnect first")
        if not (self.root / ".git").exists():
            raise GitError("Workspace has no independent Git repository; parent repositories will not be initialized or modified", code="not_repository")
        top = Path(os.fsdecode(self._git("rev-parse", "--show-toplevel").rstrip(b"\n"))).resolve()
        if top != self.root.resolve():
            raise GitError("Workspace is not an independent Git root; implicit parent-repository operations are forbidden")
        return self._git("rev-parse", "--verify", "--quiet", "HEAD", allowed=(0, 1)).decode().strip() or None

    def status(self):
        try:
            head = self._repository()
            branch = os.fsdecode(self._git("symbolic-ref", "--quiet", "HEAD", allowed=(0, 1)).strip()) or None
            # Do not traverse untracked directories; absent observations cannot imply a clean whole repository.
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
        """Read-only preview of working-tree bytes against HEAD; never execute external diff/textconv/clean programs."""
        if os.name != "posix":
            raise GitError("Safe diff preview requires POSIX dir_fd/O_NOFOLLOW")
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
                raise GitError("Baseline file exceeds 1 MiB; do not read or display truncated content")
            before = self._git("cat-file", "blob", oid)
        after = entry["data"] or b""
        if len(after) > 1024 * 1024:
            raise GitError("Working file exceeds 1 MiB; do not display truncated content")
        if b"-----BEGIN " in before and b"PRIVATE KEY-----" in before:
            raise GitError("Baseline contains a private-key marker; omit it from diff preview")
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
        """Pass actual current HEAD to the same AutomationService without another watcher."""
        head = self._repository()
        service = self.platform.automation()
        job = service.job(job_id)
        if job["workspace_id"] != self.workspace_id:
            raise PermissionError("Git job does not belong to this workspace")
        if head is None:
            raise GitError("No HEAD yet; Git change_id cannot be invented")
        return service.git_changed(job_id, change_id=head)

    def _entries(self, paths, base):
        if not isinstance(paths, (list, tuple)) or not 1 <= len(paths) <= 100:
            raise GitError("Explicitly select1–100 workspace-relative files; directories and whole-repository staging are unsupported")
        entries, total, seen = [], 0, set()
        for name in paths:
            if not isinstance(name, str) or not name or "\x00" in name or "\\" in name:
                raise GitError("Files require valid relative POSIX paths")
            path = PurePosixPath(name)
            if path.is_absolute() or any(p in {".", "..", ""} for p in name.split("/")) or name in seen:
                raise GitError("Absolute paths, duplicates and traversal are rejected")
            seen.add(name)
            private = {".git", ".agentos", ".praxismesh", ".migration", "secrets", "credentials", "credentials.json",
                       "settings.local.json", "id_rsa", "id_ed25519", "providers.live.yaml"}
            if (any(p.lower() in private or (p.lower().startswith(".env") and p != ".env.example") for p in path.parts)
                    or path.suffix.lower() in {".pem", ".key", ".p12", ".pfx", ".db", ".sqlite", ".sqlite3"}):
                raise GitError("Selected paths may contain credentials, private state or databases; automatic Git archival refused")
            old = self._git("ls-tree", "-z", base, "--", name) if base else b""
            old_mode, old_oid = None, None
            if old:
                metadata, _ = old.rstrip(b"\0").split(b"\t", 1)
                mode, kind, oid = metadata.split(b" ")
                if kind != b"blob":
                    raise GitError("Regular files only; directories/submodules are unsupported")
                old_mode, old_oid = mode.decode(), oid.decode()
            # Traverse through dir_fd/O_NOFOLLOW; project links must not expose external files.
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
                        raise GitError("Selected file is absent and not tracked by HEAD") from None
                    entries.append({"path": name, "action": "delete", "data": None, "mode": None, "oid": None})
                    continue
                with os.fdopen(source, "rb") as stream:
                    info = os.fstat(stream.fileno())
                    if not stat.S_ISREG(info.st_mode):
                        raise GitError("Regular files only; never read links, devices or FIFOs")
                    body = stream.read(2 * 1024 * 1024 + 1)
            finally:
                os.close(fd)
            total += len(body)
            if len(body) > 2 * 1024 * 1024 or total > 8 * 1024 * 1024:
                raise GitError("Single-file limit2 MiB, total deliverable limit8 MiB; never truncate before committing")
            if b"-----BEGIN " in body and b"PRIVATE KEY-----" in body:
                raise GitError("Deliverable contains a private-key marker; automatic Git archival refused")
            mode = "100755" if info.st_mode & stat.S_IXUSR else "100644"
            oid = self._git("hash-object", "--no-filters", "--stdin", data=body).decode().strip()
            if (mode, oid) != (old_mode, old_oid):
                entries.append({"path": name, "action": "write", "data": body, "mode": mode, "oid": oid})
        return entries

    def snapshot(self, task_id, paths, *, apply=False):
        """Preview by default; actual writes create refs/praxismesh/tasks/<id>only, without committing the current branch."""
        if type(apply) is not bool:
            raise GitError("apply must be an explicit bool")
        if os.name != "posix":
            raise GitError("Safe deliverable snapshots require POSIX dir_fd/O_NOFOLLOW; path protection never degrades silently")
        task = self.platform.tasks.get(task_id)
        if task.workspace_id != self.workspace_id:
            raise PermissionError("Task does not belong to this workspace")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", task.id):
            raise GitError("Task identifier cannot form a safe isolated Git ref")
        if apply and task.status not in {"succeeded", "done"}:
            raise GitError("Auto Git requires actual Task acceptance; exit0 or awaiting_acceptance is insufficient")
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
                raise GitError("Task already has a different deliverable snapshot; no overwrite, create a new task")
            commit = self._git("commit-tree", tree, *(["-p", base] if base else []),
                               data=f"Snapshot task {task.id}\n".encode()).decode().strip()
            if self._repository() != base:
                raise GitError("HEAD changed during archival; stale-HEAD snapshot will not be published")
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
                # A full/closed database may also reject the second write; never obscure an already published Git fact.
                record_error = failure
            note = f"; failure event was also not saved ({type(record_error).__name__})" if record_error else ""
            if published is not None:
                raise GitError(f"Snapshot ref was created ({published}), but platform recording failed; inspect the ref before retrying" + note) from exc
            if ref_attempted:
                raise GitError("Git ref write is not fully confirmed; inspect the ref without automatic retry:" + str(exc) + note) from exc
            if record_error:
                raise GitError("Git archival failed:" + str(exc) + note) from exc
            raise

    def _event(self, kind, task_id, payload):
        with self.platform.store.transaction() as db:
            self.platform.store.emit(db, kind, workspace_id=self.workspace_id, task_id=task_id, payload=payload)
