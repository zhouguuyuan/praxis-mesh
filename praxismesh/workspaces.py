"""Global workspace registry; reclamation affects derived platform state only, never project files or deliverables."""
from __future__ import annotations

from dataclasses import replace
import math
from pathlib import Path
import time

from .core.models import Workspace
from .core.store import Store, new_id

KINDS = {"temporary", "persistent", "external"}
POLICIES = {"deny", "read-only", "allow"}
MARKERS = (".praxismesh.toml", "pyproject.toml", "package.json", "Cargo.toml", "go.mod")


class WorkspaceBoundaryError(ValueError):
    """Directory touches workspace safety boundaries; automatic discovery may skip it, explicit registration must reject it."""


def discover_root(path: str | Path) -> Path:
    """Prefer the nearest independent Git root; otherwise nearest project marker, then the supplied directory."""
    current = Path(path).expanduser().resolve(strict=True)
    if current.is_file():
        current = current.parent
    if not current.is_dir():
        raise ValueError("Working directory must be a regular directory or a file within one")
    nearest_marker = None
    for candidate in (current, *current.parents):
        if candidate == Path.home() or candidate == Path(candidate.anchor):
            break
        if (candidate / ".git").exists():
            return candidate
        if nearest_marker is None and any((candidate / name).is_file() for name in MARKERS):
            nearest_marker = candidate
    return nearest_marker or current


class WorkspaceManager:
    def __init__(self, store: Store, *, on_recycled=None):
        if on_recycled is not None and not callable(on_recycled):
            raise ValueError("on_recycled must be a trusted host callable")
        self.store = store
        self._on_recycled = on_recycled

    def get(self, workspace_id: str) -> Workspace:
        row = self.store.connection.execute("SELECT * FROM workspaces WHERE id=?", (workspace_id,)).fetchone()
        if row is None:
            raise ValueError(f"Workspace does not exist: {workspace_id}")
        return Workspace(**dict(row))

    def list(self) -> list[Workspace]:
        return [Workspace(**dict(row)) for row in self.store.connection.execute("SELECT * FROM workspaces ORDER BY created_at,id")]

    def attach(self, path: str | Path, kind: str = "temporary", *, external_policy: str = "deny") -> Workspace:
        if kind not in KINDS or external_policy not in POLICIES:
            raise ValueError("Invalid workspace kind or external-access policy")
        root = discover_root(path)
        if not (root / ".git").exists() and not any((root / marker).is_file() for marker in MARKERS):
            # Unmarked subdirectories still match existing projects; never create one workspace per cwd.
            parents = [Path(row[0]) for row in self.store.connection.execute("SELECT root FROM workspaces")
                       if root.is_relative_to(Path(row[0]))]
            if parents:
                root = max(parents, key=lambda item: len(item.parts))
        if root in (Path.home(), Path(root.anchor)):
            raise WorkspaceBoundaryError("HOME and filesystem root cannot be workspaces")
        if root.is_relative_to(self.store.home) or self.store.home.is_relative_to(root):
            raise WorkspaceBoundaryError("Workspace and platform data directory must not overlap")
        now = time.time()
        with self.store.transaction() as db:
            existing = db.execute("SELECT id,kind FROM workspaces WHERE root=?", (str(root),)).fetchone()
            if existing:
                workspace_id = existing["id"]
                # Automatic discovery cannot downgrade persistent workspaces; explicit policy changes use configure.
                next_kind = "persistent" if kind == "persistent" else existing["kind"]
                db.execute("UPDATE workspaces SET status='active',kind=?,touched_at=? WHERE id=?", (next_kind, now, workspace_id))
                event = "workspace.activated"
            else:
                workspace_id = new_id("wsp")
                db.execute("INSERT INTO workspaces VALUES(?,?,?,?,?,?,?)", (workspace_id, str(root), kind, "active", now, now, external_policy))
                event = "workspace.discovered"
            Store.emit(db, event, workspace_id=workspace_id, payload={"root": str(root)})
        return self.get(workspace_id)

    def configure(self, workspace_id: str, *, kind: str | None = None, external_policy: str | None = None) -> Workspace:
        if kind is not None and kind not in KINDS:
            raise ValueError("Unknown workspace kind")
        if external_policy is not None and external_policy not in POLICIES:
            raise ValueError("Unknown external-access policy")
        with self.store.transaction() as db:
            current = self.get(workspace_id)
            db.execute("UPDATE workspaces SET kind=?,external_policy=?,touched_at=? WHERE id=?", (kind or current.kind, external_policy or current.external_policy, time.time(), workspace_id))
            Store.emit(db, "workspace.configured", workspace_id=workspace_id)
        return self.get(workspace_id)

    def access(self, workspace_id: str, path: str | Path, *, write: bool = False) -> Path:
        workspace = self.get(workspace_id)
        root = Path(workspace.root)
        path = (root / path).resolve()
        if path.is_relative_to(self.store.home):
            raise PermissionError("Workspace access policies cannot expose private platform state")
        if not path.is_relative_to(root):
            if workspace.external_policy == "deny" or (write and workspace.external_policy == "read-only"):
                raise PermissionError("Current policy denies access outside the workspace")
        return path

    def _busy(self, db, workspace_id, maintenance_run_id=None):
        exempt = ""
        if maintenance_run_id is not None:
            row = db.execute("SELECT r.task_id FROM runs r JOIN tasks t ON t.id=r.task_id WHERE r.id=? "
                             "AND t.workspace_id=? AND r.runtime='deterministic:workspace_maintenance' "
                             "AND r.status='running' AND t.status='running'", (maintenance_run_id, workspace_id)).fetchone()
            if row is None:
                raise ValueError("Only deterministic maintenance Runs executing within this workspace may avoid self-blocking; other tasks are not exempt")
            exempt = row[0]
        return db.execute("SELECT 1 FROM tasks WHERE workspace_id=? AND id!=? "
                          "AND status NOT IN ('succeeded','done','failed','cancelled') LIMIT 1", (workspace_id, exempt)).fetchone() is not None

    def set_status(self, workspace_id: str, status: str) -> Workspace:
        if status not in ("active", "idle", "archived"):
            raise ValueError("State must be active, idle or archived")
        with self.store.transaction() as db:
            self.get(workspace_id)
            if status != "active" and self._busy(db, workspace_id):
                raise ValueError("Workspace has undelivered tasks and cannot become idle/archived")
            db.execute("UPDATE workspaces SET status=?,touched_at=? WHERE id=?", (status, time.time(), workspace_id))
            Store.emit(db, "workspace." + status, workspace_id=workspace_id)
        return self.get(workspace_id)

    def _recycle(self, db, workspace, *, dry_run, maintenance_run_id=None):
        if workspace.kind != "temporary" or workspace.status not in ("idle", "archived", "recycled"):
            raise ValueError("Only idle/archived temporary workspaces can be reclaimed; explicitly convert persistent/external workspaces to temporary first")
        if self._busy(db, workspace.id, maintenance_run_id):
            raise ValueError("Undelivered tasks exist; reclamation refused")
        result = {"workspace_id": workspace.id, "dry_run": dry_run, "source_deleted": False,
                  "artifacts_deleted": False, "action": "Clear rebuildable project maps while preserving source files, tasks, logs, memories and deliverables"}
        if not dry_run:
            db.execute("DELETE FROM project_maps WHERE workspace_id=?", (workspace.id,))
            db.execute("DELETE FROM map_baselines WHERE workspace_id=?", (workspace.id,))
            db.execute("UPDATE workspaces SET status='recycled' WHERE id=?", (workspace.id,))
            if self._on_recycled is not None:
                result["disabled_jobs"] = self._on_recycled(db, workspace.id)
            Store.emit(db, "workspace.recycled", workspace_id=workspace.id, payload=result)
        return result

    def recycle(self, workspace_id: str, *, dry_run: bool = True) -> dict:
        if type(dry_run) is not bool:
            raise ValueError("dry_run must be an explicit bool")
        with self.store.transaction() as db:
            return self._recycle(db, self.get(workspace_id), dry_run=dry_run)

    def maintain(self, *, now: float | None = None, idle_after: float = 86400,
                 archive_after: float = 604800, recycle_after: float = 2592000,
                 workspace_id: str | None = None, dry_run: bool = False,
                 maintenance_run_id: str | None = None) -> list[dict]:
        now = time.time() if now is None else now
        if (any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
                for value in (now, idle_after, archive_after, recycle_after))
                or not 0 <= idle_after <= archive_after <= recycle_after or type(dry_run) is not bool):
            raise ValueError("Maintenance time must be finite, thresholds monotonic/nonnegative and dry_run bool")
        if maintenance_run_id is not None and workspace_id is None:
            raise ValueError("Maintenance Runs can maintain their explicit workspace only, without cross-workspace exemptions")
        candidates = [self.get(workspace_id)] if workspace_id is not None else self.list()
        actions = []
        for candidate in candidates:
            with self.store.transaction() as db:
                # Share the busy-check/state-change/cache-reclamation transaction; never use stale out-of-transaction ages.
                workspace = self.get(candidate.id)
                age = now - workspace.touched_at
                if self._busy(db, workspace.id, maintenance_run_id) or workspace.status == "recycled":
                    continue
                target = "archived" if age >= archive_after else "idle" if age >= idle_after else None
                if target and workspace.status != target:
                    if not dry_run:
                        # Maintenance does not refresh last-use time, which would prevent reaching reclamation thresholds.
                        db.execute("UPDATE workspaces SET status=? WHERE id=?", (target, workspace.id))
                        Store.emit(db, "workspace." + target, workspace_id=workspace.id)
                    actions.append({"workspace_id": workspace.id, "status": target, "dry_run": dry_run})
                    workspace = replace(workspace, status=target)
                if workspace.kind == "temporary" and age >= recycle_after:
                    actions.append(self._recycle(db, workspace, dry_run=dry_run, maintenance_run_id=maintenance_run_id))
        return actions
