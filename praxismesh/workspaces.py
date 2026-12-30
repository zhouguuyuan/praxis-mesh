"""全局工作空间登记；回收只作用于平台派生状态，不删除项目或成果。"""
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
    """目录触及工作区安全边界；自动接入可跳过，显式登记仍须拒绝。"""


def discover_root(path: str | Path) -> Path:
    """优先最近独立 Git 根；非 Git 项目取最近项目标记，否则保持传入目录。"""
    current = Path(path).expanduser().resolve(strict=True)
    if current.is_file():
        current = current.parent
    if not current.is_dir():
        raise ValueError("工作目录必须是普通目录或其中的文件")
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
            raise ValueError("on_recycled 必须是可信宿主 callable")
        self.store = store
        self._on_recycled = on_recycled

    def get(self, workspace_id: str) -> Workspace:
        row = self.store.connection.execute("SELECT * FROM workspaces WHERE id=?", (workspace_id,)).fetchone()
        if row is None:
            raise ValueError(f"工作空间不存在：{workspace_id}")
        return Workspace(**dict(row))

    def list(self) -> list[Workspace]:
        return [Workspace(**dict(row)) for row in self.store.connection.execute("SELECT * FROM workspaces ORDER BY created_at,id")]

    def project_root(self, path: str | Path) -> Path:
        root = discover_root(path)
        if not (root / ".git").exists() and not any((root / marker).is_file() for marker in MARKERS):
            # 无项目标记的子目录仍应匹配既有项目，不能每个 cwd 新建一个工作空间。
            parents = [Path(row[0]) for row in self.store.connection.execute("SELECT root FROM workspaces")
                       if root.is_relative_to(Path(row[0]))]
            if parents:
                root = max(parents, key=lambda item: len(item.parts))
        return root

    def attach(self, path: str | Path, kind: str = "temporary", *, external_policy: str = "deny",
               exact_root: bool = False) -> Workspace:
        if kind not in KINDS or external_policy not in POLICIES:
            raise ValueError("工作空间类型或外部访问策略无效")
        root = self.project_root(path)
        if exact_root and root != Path(path).expanduser().resolve(strict=True):
            raise WorkspaceBoundaryError(f"指定目录不是项目根，请明确选择：{root}")
        if root in (Path.home(), Path(root.anchor)):
            raise WorkspaceBoundaryError("不能把 HOME 或文件系统根作为工作空间")
        if root.is_relative_to(self.store.home) or self.store.home.is_relative_to(root):
            raise WorkspaceBoundaryError("工作空间与平台数据目录不能重叠")
        now = time.time()
        with self.store.transaction() as db:
            existing = db.execute("SELECT id,kind FROM workspaces WHERE root=?", (str(root),)).fetchone()
            if existing:
                if exact_root and existing["kind"] == "external" and kind != "external":
                    raise WorkspaceBoundaryError("不能通过部署改变外部工作空间的访问边界")
                workspace_id = existing["id"]
                # 自动发现不得把持久工作空间降级，显式策略变更走 configure。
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
            raise ValueError("未知工作空间类型")
        if external_policy is not None and external_policy not in POLICIES:
            raise ValueError("未知外部访问策略")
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
            raise PermissionError("工作空间不能通过访问策略读取平台私有状态")
        if not path.is_relative_to(root):
            if workspace.external_policy == "deny" or (write and workspace.external_policy == "read-only"):
                raise PermissionError("工作空间外访问被当前策略拒绝")
        return path

    def _busy(self, db, workspace_id, maintenance_run_id=None):
        exempt = ""
        if maintenance_run_id is not None:
            row = db.execute("SELECT r.task_id FROM runs r JOIN tasks t ON t.id=r.task_id WHERE r.id=? "
                             "AND t.workspace_id=? AND r.runtime='deterministic:workspace_maintenance' "
                             "AND r.status='running' AND t.status='running'", (maintenance_run_id, workspace_id)).fetchone()
            if row is None:
                raise ValueError("仅允许当前空间正在执行的确定性维护 Run 避免自我阻塞，不豁免其他任务")
            exempt = row[0]
        from .coordination import has_active_claim
        if has_active_claim(db, workspace_id):
            return True
        return db.execute("SELECT 1 FROM tasks WHERE workspace_id=? AND id!=? "
                          "AND status NOT IN ('succeeded','done','failed','cancelled') LIMIT 1", (workspace_id, exempt)).fetchone() is not None

    def set_status(self, workspace_id: str, status: str) -> Workspace:
        if status not in ("active", "idle", "archived"):
            raise ValueError("状态只能是 active、idle 或 archived")
        with self.store.transaction() as db:
            self.get(workspace_id)
            if status != "active" and self._busy(db, workspace_id):
                raise ValueError("工作空间有未交付任务，不能闲置或归档")
            db.execute("UPDATE workspaces SET status=?,touched_at=? WHERE id=?", (status, time.time(), workspace_id))
            Store.emit(db, "workspace." + status, workspace_id=workspace_id)
        return self.get(workspace_id)

    def _recycle(self, db, workspace, *, dry_run, maintenance_run_id=None):
        if workspace.kind != "temporary" or workspace.status not in ("idle", "archived", "recycled"):
            raise ValueError("只回收闲置或归档的临时工作空间；持久或外部工作空间须显式转为 temporary")
        if self._busy(db, workspace.id, maintenance_run_id):
            raise ValueError("存在未交付任务，拒绝回收")
        result = {"workspace_id": workspace.id, "dry_run": dry_run, "source_deleted": False,
                  "artifacts_deleted": False, "action": "清除可重建项目地图，保留源文件、任务、日志、记忆与成果"}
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
            raise ValueError("dry_run 必须是明确 bool")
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
            raise ValueError("维护时间须有限，阈值单调递增且非负，dry_run 须为 bool")
        if maintenance_run_id is not None and workspace_id is None:
            raise ValueError("维护 Run 只能维护其明确工作空间，不跨空间豁免")
        candidates = [self.get(workspace_id)] if workspace_id is not None else self.list()
        actions = []
        for candidate in candidates:
            with self.store.transaction() as db:
                # 与 busy 检查、状态变更及缓存回收同事务；不使用事务外过时的年龄。
                workspace = self.get(candidate.id)
                age = now - workspace.touched_at
                if self._busy(db, workspace.id, maintenance_run_id) or workspace.status == "recycled":
                    continue
                target = "archived" if age >= archive_after else "idle" if age >= idle_after else None
                if target and workspace.status != target:
                    if not dry_run:
                        # 维护不刷新最近使用时间，否则永远达不到回收阈值。
                        db.execute("UPDATE workspaces SET status=? WHERE id=?", (target, workspace.id))
                        Store.emit(db, "workspace." + target, workspace_id=workspace.id)
                    actions.append({"workspace_id": workspace.id, "status": target, "dry_run": dry_run})
                    workspace = replace(workspace, status=target)
                if workspace.kind == "temporary" and age >= recycle_after:
                    actions.append(self._recycle(db, workspace, dry_run=dry_run, maintenance_run_id=maintenance_run_id))
        return actions
