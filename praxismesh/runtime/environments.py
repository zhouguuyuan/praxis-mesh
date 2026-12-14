"""On-demand execution environments; default Local, without networking, image pulls or dirty-worktree deletion."""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import subprocess
from typing import Callable
from uuid import uuid4


def checked(argv, *, cwd=None):
    return subprocess.run(argv, cwd=cwd, text=True, capture_output=True, timeout=20, check=True)


def valid_argv(argv):
    if not argv or any(not isinstance(arg, str) or "\x00" in arg for arg in argv):
        raise ValueError("Execution command must be a nonempty argument list")
    if not argv[0] or argv[0].startswith("-"):
        raise ValueError("Invalid executable")


@dataclass
class ExecutionPlan:
    argv: list[str]
    cwd: Path
    metadata: dict
    cleanup: Callable[[], dict] = field(repr=False)
    started: bool = False
    _closed: bool = False

    def close(self):
        if not self._closed:
            self.metadata["cleanup"] = self.cleanup()
            self._closed = True
        return self.metadata

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class LocalEnvironment:
    name = "local"

    def prepare(self, argv, cwd, access="read-write"):
        valid_argv(argv)
        root = Path(cwd).resolve(strict=True)
        if not root.is_dir():
            raise ValueError("Local working directory must exist")
        return ExecutionPlan(list(argv), root, {"kind": self.name, "cwd": str(root)},
                             lambda: {"status": "not_needed"})


class WorktreeEnvironment:
    name = "worktree"

    def __init__(self, parent, *, remove_clean=False):
        self.parent = Path(parent).expanduser().resolve()
        self.remove_clean = remove_clean

    def prepare(self, argv, cwd, access="read-write"):
        valid_argv(argv)
        cwd = Path(cwd).resolve(strict=True)
        root = Path(checked(["git", "-C", str(cwd), "rev-parse", "--show-toplevel"]).stdout.strip())
        relative = cwd.relative_to(root)
        target = self.parent / ("worktree_" + uuid4().hex)
        if target.is_relative_to(root):
            raise ValueError("Isolated worktree must be outside the source repository to avoid recursive scanning and source pollution")
        self.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Use only current HEAD; do not copy uncommitted changes or commit/push user code.
        checked(["git", "-C", str(root), "worktree", "add", "--detach", str(target), "HEAD"])
        initial_head = checked(["git", "-C", str(target), "rev-parse", "--verify", "HEAD"]).stdout.strip()
        metadata = {"kind": self.name, "source_root": str(root), "root": str(target),
                    "initial_head": initial_head, "includes_uncommitted_changes": False}

        def cleanup():
            if not self.remove_clean:
                return {"status": "retained", "reason": "Worktrees are retained by default to preserve undelivered work"}
            status = checked(["git", "-C", str(target), "status", "--porcelain=v1",
                              "--untracked-files=all", "--ignored=matching"]).stdout
            if status:
                return {"status": "retained", "reason": "Contains modified, untracked or ignored files"}
            head = checked(["git", "-C", str(target), "rev-parse", "--verify", "HEAD"]).stdout.strip()
            if head != initial_head:
                return {"status": "retained", "reason": "Worktree HEAD changed; retain undelivered commits", "head": head}
            checked(["git", "-C", str(root), "worktree", "remove", str(target)])
            return {"status": "removed_clean_worktree"}

        plan = ExecutionPlan(list(argv), target / relative, metadata, cleanup)
        if not plan.cwd.is_dir():
            metadata["cleanup"] = {"status": "retained", "reason": "Current directory is absent from HEAD"}
            raise ValueError(f"Working directory is absent from committed HEAD; created worktree retained at {target}")
        return plan


class SSHEnvironment:
    name = "ssh"

    def __init__(self, target, remote_cwd, *, executable="ssh", config_file=None):
        if not isinstance(target, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.@:\[\]-]*", target):
            raise ValueError("SSH target must be an explicit host or user@host without options/control characters")
        remote = PurePosixPath(remote_cwd)
        if not remote.is_absolute() or any(ord(char) < 32 for char in str(remote_cwd)):
            raise ValueError("SSH working directory must be an absolute remote path without control characters")
        self.target, self.remote_cwd, self.executable = target, str(remote), executable
        self.config_file = None
        if config_file is not None:
            if not isinstance(config_file, (str, Path)) or not str(config_file).strip() or any(
                ord(char) < 32 or ord(char) == 127 for char in str(config_file)
            ):
                raise ValueError("SSH configuration must be an explicit local file path")
            selected = Path(config_file).expanduser().resolve(strict=True)
            if not selected.is_file():
                raise ValueError("SSH configuration must be a regular file")
            self.config_file = selected

    def prepare(self, argv, cwd, access="read-write"):
        valid_argv(argv)
        if access == "read-only":
            raise NotImplementedError("SSH transport cannot guarantee remote read-only execution; explicit remote isolation policy required")
        # OpenSSH delegates remote commands to a Shell; quote every data argument here.
        remote_command = f"cd -- {shlex.quote(self.remote_cwd)} && exec {shlex.join(argv)}"
        command = [self.executable, "-T", "-a", "-x", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
                   "-o", "ClearAllForwardings=yes", "-o", "PermitLocalCommand=no"]
        if self.config_file is not None:
            command.extend(["-F", str(self.config_file)])
        command.extend(["--", self.target, remote_command])
        return ExecutionPlan(command, Path(cwd).resolve(strict=True), {
            "kind": self.name, "target": self.target, "remote_cwd": self.remote_cwd,
            "cancel_scope": "local_transport_only", "remote_exit_verified": False,
        }, lambda: {"status": "remote_unknown", "reason": "SSH disconnection does not prove all remote descendants terminated"})


class ContainerEnvironment:
    name = "container"
    supports_read_only = True

    def __init__(self, image, *, executable="docker", memory_mb=512, cpus=1.0,
                 daemon_socket="/var/run/docker.sock"):
        if not isinstance(image, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/:@-]*", image):
            raise ValueError("An explicit container image is required, not a CLI option")
        if type(memory_mb) is not int or memory_mb < 32:
            raise ValueError("Container memory budget must be an integer of at least 32 MiB")
        if not math.isfinite(cpus) or cpus <= 0:
            raise ValueError("Container CPU budget must be finite and positive")
        socket = Path(daemon_socket).expanduser()
        if not socket.is_absolute() or any(ord(char) < 32 for char in str(socket)):
            raise ValueError("Container daemon requires an explicit local absolute socket path")
        self.engine = [executable, f"--host=unix://{socket}"]
        self.image, self.executable, self.memory_mb, self.cpus = image, executable, memory_mb, cpus

    def prepare(self, argv, cwd, access="read-write"):
        valid_argv(argv)
        if access not in {"read-only", "read-write"}:
            raise ValueError("Unknown container access policy")
        root = Path(cwd).resolve(strict=True)
        if not root.is_dir() or "," in str(root) or any(ord(char) < 32 for char in str(root)):
            raise ValueError("Container bind directory must exist without commas or control characters")
        token = uuid4().hex
        name = "praxismesh-" + token
        label = "praxismesh.run-owner=" + token
        mount = f"type=bind,src={root},dst=/workspace"
        if access == "read-only":
            mount += ",readonly"
        command = [*self.engine, "run", "--rm", "--interactive", "--pull=never", "--name", name,
                   "--label", label, "--network=none", "--cap-drop=ALL",
                   "--security-opt=no-new-privileges", "--pids-limit=128",
                   f"--memory={self.memory_mb}m", f"--cpus={self.cpus}",
                   "--user", f"{os.getuid()}:{os.getgid()}", "--read-only",
                   "--tmpfs", "/tmp:rw,noexec,nosuid,size=128m", "--mount", mount,
                   "--workdir", "/workspace", "--entrypoint", argv[0], self.image, *argv[1:]]
        metadata = {"kind": self.name, "name": name, "image": self.image,
                    "network": "none", "pull": "never", "host_credentials_mounted": False}
        plan = ExecutionPlan(command, root, metadata, lambda: {})

        def cleanup():
            if not plan.started:
                return {"status": "not_started"}
            inspection = subprocess.run(
                [*self.engine, "container", "inspect", name, "--format", "{{json .Config.Labels}}"],
                text=True, capture_output=True, timeout=10,
            )
            if inspection.returncode:
                if "No such" in inspection.stderr:
                    return {"status": "not_present", "inspect_exit_code": inspection.returncode}
                raise RuntimeError(f"Cannot inspect this container; no removal attempted:{inspection.stderr.strip()}")
            labels = json.loads(inspection.stdout)
            if not isinstance(labels, dict) or labels.get("praxismesh.run-owner") != token:
                raise RuntimeError("Container ownership labels mismatch; cleanup rejected")
            result = checked([*self.engine, "container", "rm", "--force", name])
            return {"status": "removed_owned_container", "exit_code": result.returncode}

        plan.cleanup = cleanup
        return plan
