"""插件生命周期唯一服务；Core/CLI/API只消费公开方法，不读取内部数据库。"""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import time

from .manifest import MANIFEST_FILE, PROFILES, Manifest, PluginError, UnsupportedPlugin, identifier, version
from .sdk import HostServices, Invocation, PluginSDK, _data, _permissions
from .sources import (OWNER_MARKER, PackageLimits, copy_package, extract_github, fetch_github,
                      github_source, package_subdirectory, select_package)


def _safe_directory(path: Path):
    for candidate in (path, *path.parents):
        if candidate.is_symlink():
            raise PluginError("unsafe_state", "插件状态路径不能包含符号链接")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not path.is_dir():
        raise PluginError("unsafe_state", "插件状态路径不是目录")


class Registry:
    """固定来源的插件索引数据；索引不是可信签名、权限批准或执行授权。"""

    def __init__(self, document: dict):
        if (not isinstance(document, dict) or document.keys() != {"schema", "plugins"}
                or document["schema"] != "agentos.plugin-index/1"
                or not isinstance(document["plugins"], list) or len(document["plugins"]) > 256):
            raise PluginError("invalid_registry", "不支持的插件索引结构")
        self._entries = {}
        for entry in document["plugins"]:
            required = {"id", "repository", "revision", "version", "description"}
            if (not isinstance(entry, dict) or not required <= entry.keys()
                    or entry.keys() - (required | {"subdirectory"})):
                raise PluginError("invalid_registry", "索引条目须完整，仅可额外声明 subdirectory")
            if "subdirectory" in entry:
                if not isinstance(entry["subdirectory"], str):
                    raise PluginError("invalid_subdirectory", "索引 subdirectory 须为相对目录字符串")
                package_subdirectory(entry["subdirectory"])
            key = identifier(entry["id"])
            if key in self._entries or not isinstance(entry["description"], str) or len(entry["description"]) > 2000:
                raise PluginError("invalid_registry", "索引条目重复或描述无效")
            github_source(entry["repository"], entry["revision"])
            self._entries[key] = {**entry, "version": version(entry["version"])}

    @classmethod
    def read(cls, path: str | Path):
        with Path(path).open("rb") as stream:
            raw = stream.read(256 * 1024 + 1)
        if len(raw) > 256 * 1024:
            raise PluginError("invalid_registry", "索引超过 256 KiB")
        try:
            return cls(json.loads(raw))
        except (ValueError, UnicodeError) as exc:
            if isinstance(exc, PluginError):
                raise
            raise PluginError("invalid_registry", "索引不是合法 JSON") from exc

    def entries(self) -> list[dict]:
        return [deepcopy(row) for _, row in sorted(self._entries.items())]

    def get(self, plugin_id: str) -> dict:
        if plugin_id not in self._entries:
            raise PluginError("not_found", "插件不在此索引中")
        return deepcopy(self._entries[plugin_id])


class PluginManager:
    def __init__(self, home: str | Path | None = None, *, platform_version: str | None = None,
                 sdk: PluginSDK | None = None, limits: PackageLimits | None = None, sandbox=None):
        if platform_version is None:
            from praxismesh import __version__
            platform_version = __version__
        self.platform_version = version(platform_version)
        base = home or os.environ.get("PRAXISMESH_DATA_HOME") or Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "praxismesh"
        self.root = Path(base).expanduser().absolute() / "plugins"
        self.packages = self.root / "packages"
        self.staging = self.root / "staging"
        # 首次从插件入口创建数据根时也要满足 Store 的私有权限约束；mkdir 的 parents 不继承 mode。
        for path in (self.root.parent, self.root, self.packages, self.staging):
            _safe_directory(path)
        self.database = self.root / "registry.sqlite3"
        if self.database.is_symlink():
            raise PluginError("unsafe_state", "插件注册数据库不能是符号链接")
        self.sdk = sdk or PluginSDK()
        # 沙箱只能由可信宿主显式注入；Manifest、Profile 或权限勾选不能启用执行器。
        self.sandbox = sandbox
        self.limits = limits or PackageLimits()
        with self._transaction() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS plugins(
                    id TEXT PRIMARY KEY, selected_version TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 0, grants_json TEXT NOT NULL DEFAULT '[]');
                CREATE TABLE IF NOT EXISTS versions(
                    id TEXT NOT NULL, version TEXT NOT NULL, manifest_json TEXT NOT NULL,
                    source_json TEXT NOT NULL, installed_at REAL NOT NULL, PRIMARY KEY(id,version));
                CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
                INSERT OR IGNORE INTO settings VALUES('profile','minimal');
            """)
        self.database.chmod(0o600)

    @contextmanager
    def _transaction(self):
        conn = sqlite3.connect(self.database, timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _slot(self, plugin_id: str, selected_version: str) -> Path:
        identifier(plugin_id)
        selected_version = version(selected_version)
        path = self.packages / plugin_id / selected_version
        for candidate in (path, path.parent, self.packages):
            if candidate.is_symlink():
                raise PluginError("unsafe_state", "插件快照路径不能是符号链接")
        return path

    def _load(self, conn, plugin_id: str, selected_version: str | None = None):
        identifier(plugin_id)
        row = conn.execute("SELECT * FROM plugins WHERE id=?", (plugin_id,)).fetchone()
        if row is None:
            raise PluginError("not_found", f"插件 {plugin_id!r} 未安装")
        selected_version = selected_version or row["selected_version"]
        installed = conn.execute("SELECT * FROM versions WHERE id=? AND version=?", (plugin_id, selected_version)).fetchone()
        if installed is None:
            raise PluginError("not_found", "指定插件版本未安装")
        manifest = Manifest.from_json(json.loads(installed["manifest_json"]))
        return row, installed, manifest

    def _support(self, extension, permissions=()):
        if extension.kind == "process" and self.sandbox is not None:
            if "network" in permissions:
                return {"supported": False, "reason": "单进程沙箱不提供网络，不能共享宿主网络"}
            return self.sandbox.support()
        return self.sdk.support(extension)

    def _public(self, conn, plugin_id: str) -> dict:
        row, installed, manifest = self._load(conn, plugin_id)
        support = [{"id": extension.id, "point": extension.point, **self._support(extension, manifest.permissions)}
                   for extension in manifest.extensions]
        return {"id": manifest.id, "version": manifest.version, "enabled": bool(row["enabled"]),
                "granted_permissions": json.loads(row["grants_json"]), "manifest": manifest.to_dict(),
                "source": json.loads(installed["source_json"]), "installed_at": installed["installed_at"],
                "compatible": manifest.compatible(self.platform_version), "extensions": support,
                "execution_supported": all(item["supported"] for item in support)}

    def list(self) -> list[dict]:
        with self._transaction() as conn:
            return [self._public(conn, row["id"]) for row in conn.execute("SELECT id FROM plugins ORDER BY id").fetchall()]

    def get(self, plugin_id: str) -> dict:
        with self._transaction() as conn:
            return self._public(conn, plugin_id)

    def versions(self, plugin_id: str) -> list[dict]:
        with self._transaction() as conn:
            self._load(conn, plugin_id)
            return [{"version": row["version"], "source": json.loads(row["source_json"]), "installed_at": row["installed_at"]}
                    for row in conn.execute("SELECT * FROM versions WHERE id=? ORDER BY installed_at", (plugin_id,))]

    def _commit_install(self, snapshot: Path, *, source: dict, expected_id=None, expected_version=None) -> dict:
        manifest_path = snapshot / MANIFEST_FILE
        if not manifest_path.is_file() or manifest_path.is_symlink():
            raise PluginError("manifest_missing", f"包根目录必须有 {MANIFEST_FILE}")
        with manifest_path.open("rb") as stream:
            manifest = Manifest.parse(stream.read(64 * 1024 + 1))
        if expected_id is not None and manifest.id != expected_id:
            raise PluginError("identity_mismatch", "Manifest id 与索引条目不一致")
        if expected_version is not None and manifest.version != version(expected_version):
            raise PluginError("version_mismatch", "Manifest version 与明确请求的版本不一致")
        if not manifest.compatible(self.platform_version):
            raise PluginError("incompatible", f"插件需要 PraxisMesh {manifest.requires_praxismesh}，当前为 {self.platform_version}")
        target = self._slot(manifest.id, manifest.version)
        moved = False
        try:
            with self._transaction() as conn:
                if conn.execute("SELECT 1 FROM versions WHERE id=? AND version=?", (manifest.id, manifest.version)).fetchone():
                    raise PluginError("already_installed", "此版本已安装；不会覆盖同版本快照")
                if target.exists():
                    raise PluginError("unregistered_snapshot", "目标快照已存在但未登记；保留原件，不覆盖")
                _safe_directory(target.parent)
                (snapshot / OWNER_MARKER).write_text(json.dumps({"schema": 1, "id": manifest.id, "version": manifest.version}))
                os.rename(snapshot, target)
                moved = True
                conn.execute("INSERT OR IGNORE INTO plugins(id,selected_version) VALUES(?,?)", (manifest.id, manifest.version))
                conn.execute("INSERT INTO versions VALUES(?,?,?,?,?)",
                             (manifest.id, manifest.version, json.dumps(manifest.to_dict()), json.dumps(source), time.time()))
                record = self._public(conn, manifest.id)
        except BaseException:
            if moved and target.is_dir() and not target.is_symlink():
                shutil.rmtree(target)
            raise
        return {**record, "installed_version": manifest.version,
                "selected_unchanged": record["version"] != manifest.version}

    def install_directory(self, directory: str | Path, *, expected_id=None, expected_version=None) -> dict:
        source = Path(directory).expanduser().resolve(strict=True)
        with tempfile.TemporaryDirectory(prefix="local-", dir=self.staging) as temporary:
            snapshot = Path(temporary) / "snapshot"
            copy_package(source, snapshot, self.limits)
            return self._commit_install(snapshot, source={"kind": "local_snapshot", "path": str(source)},
                                        expected_id=expected_id, expected_version=expected_version)

    def install_github(self, repository: str, revision: str, *, expected_id=None, expected_version=None,
                       downloader=None, network_proxy="http://127.0.0.1:7890", subdirectory=None) -> dict:
        url = github_source(repository, revision)
        subdirectory = package_subdirectory(subdirectory)
        # 每次下载与解包独享新目录；编写的Python/脚本始终在源码目录，不从下载目录启动解释器。
        with tempfile.TemporaryDirectory(prefix="github-", dir=self.staging) as temporary:
            root = Path(temporary)
            data = (downloader(url, self.limits.max_download_bytes) if downloader else
                    fetch_github(url, self.limits.max_download_bytes, proxy=network_proxy))
            if not isinstance(data, bytes) or len(data) > self.limits.max_download_bytes:
                raise PluginError("download_limit", "下载器没有返回预算内的归档 bytes")
            (root / "download.tar.gz").write_bytes(data)
            extracted = root / "extracted"
            extracted.mkdir(mode=0o700)
            repository_root = extract_github(data, extracted, self.limits, subdirectory=subdirectory)
            package = select_package(repository_root, subdirectory)
            snapshot = root / "snapshot"
            copy_package(package, snapshot, self.limits)
            source = {"kind": "github", "repository": repository, "revision": revision.lower()}
            if subdirectory is not None:
                source["subdirectory"] = subdirectory
            return self._commit_install(snapshot, source=source,
                                        expected_id=expected_id, expected_version=expected_version)

    def install_from_registry(self, registry: Registry, plugin_id: str, **kwargs) -> dict:
        row = registry.get(plugin_id)
        if "subdirectory" in kwargs:
            raise PluginError("source_mismatch", "索引安装不能覆盖条目绑定的 subdirectory")
        return self.install_github(row["repository"], row["revision"], expected_id=row["id"],
                                   expected_version=row["version"], subdirectory=row.get("subdirectory"), **kwargs)

    def _can_enable(self, manifest: Manifest, grants: frozenset[str]):
        if not manifest.compatible(self.platform_version):
            raise PluginError("incompatible", "插件与当前平台版本不兼容")
        if not set(manifest.permissions) <= grants:
            raise PluginError("permission_required", "插件请求了尚未明确授予的权限；不会自动放行")
        for extension in manifest.extensions:
            support = self._support(extension, manifest.permissions)
            if not support["supported"]:
                raise UnsupportedPlugin(support["reason"])

    def enable(self, plugin_id: str, *, granted_permissions=()) -> dict:
        explicit = _permissions(granted_permissions)
        with self._transaction() as conn:
            row, _, manifest = self._load(conn, plugin_id)
            if not explicit <= set(manifest.permissions):
                raise PluginError("invalid_permission", "不能授予 Manifest 未声明的权限")
            grants = _permissions(json.loads(row["grants_json"])) | explicit
            self._can_enable(manifest, grants)
            conn.execute("UPDATE plugins SET enabled=1,grants_json=? WHERE id=?", (json.dumps(sorted(grants)), plugin_id))
            return self._public(conn, plugin_id)

    def disable(self, plugin_id: str) -> dict:
        with self._transaction() as conn:
            self._load(conn, plugin_id)
            conn.execute("UPDATE plugins SET enabled=0 WHERE id=?", (plugin_id,))
            return self._public(conn, plugin_id)

    def select_version(self, plugin_id: str, selected_version: str) -> dict:
        selected_version = version(selected_version)
        with self._transaction() as conn:
            row, installed, manifest = self._load(conn, plugin_id, selected_version)
            _, current, _ = self._load(conn, plugin_id)
            if (selected_version != row["selected_version"] and
                    any(json.loads(item["source_json"]).get("deployment") for item in (installed, current))):
                raise PluginError("deployment_conflict", "已部署插件须使用 activate-version 切换，以确认服务停止、配置沿用与失败恢复")
            if not manifest.compatible(self.platform_version):
                raise PluginError("incompatible", "目标版本与当前平台不兼容")
            grants = _permissions(json.loads(row["grants_json"])) & set(manifest.permissions)
            enabled = bool(row["enabled"])
            try:
                self._can_enable(manifest, grants)
            except PluginError:
                enabled = False
            conn.execute("UPDATE plugins SET selected_version=?,enabled=?,grants_json=? WHERE id=?",
                         (selected_version, int(enabled), json.dumps(sorted(grants)), plugin_id))
            return self._public(conn, plugin_id)

    async def invoke(self, plugin_id: str, extension_id: str, arguments: dict | None = None, *,
                     host: HostServices | None = None, workspace=None, workspace_access="read-only"):
        with self._transaction() as conn:
            row, _, manifest = self._load(conn, plugin_id)
            if not row["enabled"]:
                raise PluginError("disabled", "插件未启用")
            grants = _permissions(json.loads(row["grants_json"])) & set(manifest.permissions)
            self._can_enable(manifest, grants)
            extension = next((item for item in manifest.extensions if item.id == extension_id), None)
            if extension is None:
                raise PluginError("not_found", "插件没有此扩展")
        arguments = {} if arguments is None else arguments
        if not isinstance(arguments, dict):
            raise PluginError("invalid_data", "插件参数必须是对象")
        invocation = Invocation(manifest.id, manifest.version, extension, _data(arguments), frozenset(grants))
        if extension.kind == "process":
            result = await self.sandbox.invoke(invocation, self._slot(manifest.id, manifest.version),
                                               workspace=workspace, workspace_access=workspace_access,
                                               protected=(self.root.parent,))
        else:
            if workspace is not None:
                raise PluginError("invalid_access", "workspace 挂载参数只适用于显式进程沙箱")
            result = await self.sdk.invoke(invocation, host)
        return {"plugin_id": manifest.id, "version": manifest.version, "extension_id": extension.id,
                "instruction_priority": "data_only", "result": result}

    def apply_profile(self, name: str, *, custom: list[str] | None = None) -> dict:
        if not isinstance(name, str) or name.lower() not in PROFILES:
            raise PluginError("invalid_profile", "Profile 必须是 Minimal/Developer/Team/Researcher/Automation/Custom")
        name = name.lower()
        if (name == "custom" and (not isinstance(custom, list) or any(not isinstance(item, str) for item in custom)
                                  or len(set(custom)) != len(custom))):
            raise PluginError("invalid_profile", "Custom 必须显式提供不重复的插件ID数组")
        if name != "custom" and custom is not None:
            raise PluginError("invalid_profile", "仅 Custom 接受自定义插件列表")
        result = {"profile": name, "enabled": [], "disabled": [], "blocked": []}
        with self._transaction() as conn:
            ids = [row["id"] for row in conn.execute("SELECT id FROM plugins ORDER BY id").fetchall()]
            if name == "custom" and not set(custom) <= set(ids):
                raise PluginError("not_found", "Custom 包含未安装插件")
            for plugin_id in ids:
                row, _, manifest = self._load(conn, plugin_id)
                selected = plugin_id in custom if name == "custom" else name in manifest.profiles if name != "minimal" else False
                if selected:
                    try:
                        self._can_enable(manifest, _permissions(json.loads(row["grants_json"])))
                    except PluginError as exc:
                        result["blocked"].append({"id": plugin_id, "code": exc.code, "message": str(exc)})
                        conn.execute("UPDATE plugins SET enabled=0 WHERE id=?", (plugin_id,))
                    else:
                        conn.execute("UPDATE plugins SET enabled=1 WHERE id=?", (plugin_id,))
                        result["enabled"].append(plugin_id)
                else:
                    conn.execute("UPDATE plugins SET enabled=0 WHERE id=?", (plugin_id,))
                    result["disabled"].append(plugin_id)
            conn.execute("UPDATE settings SET value=? WHERE key='profile'", (name,))
        return result

    def profile(self) -> str:
        with self._transaction() as conn:
            return conn.execute("SELECT value FROM settings WHERE key='profile'").fetchone()[0]

    def uninstall(self, plugin_id: str) -> dict:
        plugin = self.get(plugin_id)
        if plugin["source"].get("deployment", {}).get("service"):
            from .deployment import control_service
            control_service(self, plugin_id, "off")
        # 先检查真实目标与所有权，再移入自有临时区；事务失败时恢复，不触碰原始源码目录。
        moved = []
        temporary = Path(tempfile.mkdtemp(prefix="uninstall-", dir=self.staging))
        try:
            try:
                with self._transaction() as conn:
                    self._load(conn, plugin_id)
                    versions = conn.execute("SELECT version FROM versions WHERE id=?", (plugin_id,)).fetchall()
                    for index, row in enumerate(versions):
                        path = self._slot(plugin_id, row["version"])
                        marker = path / OWNER_MARKER
                        if not path.is_dir() or marker.is_symlink() or not marker.is_file() or marker.stat().st_size > 4096:
                            raise PluginError("ownership_unknown", "快照不存在或所有权不明；拒绝删除")
                        try:
                            owner = json.loads(marker.read_text())
                        except (ValueError, OSError) as exc:
                            raise PluginError("ownership_unknown", "安装所有权记录不可读；拒绝删除") from exc
                        if owner != {"schema": 1, "id": plugin_id, "version": row["version"]}:
                            raise PluginError("ownership_unknown", "安装所有权记录不匹配；拒绝删除")
                        trash = Path(temporary) / str(index)
                        os.rename(path, trash)
                        moved.append((path, trash))
                    conn.execute("DELETE FROM versions WHERE id=?", (plugin_id,))
                    conn.execute("DELETE FROM plugins WHERE id=?", (plugin_id,))
            except BaseException:
                recovery_errors = []
                for path, trash in reversed(moved):
                    try:
                        if path.exists() or path.is_symlink():
                            raise OSError("原位置已被其他内容占用")
                        if trash.exists():
                            os.rename(trash, path)
                    except OSError as exc:
                        recovery_errors.append(type(exc).__name__)
                if recovery_errors:
                    raise PluginError("uninstall_recovery_required", f"恢复受阻，快照保留在 {temporary}；不得自动删除")
                shutil.rmtree(temporary)
                raise
            # 只回收本方法实际移入的快照；失败时保留残件位置，不把未知清理报告为成功。
            shutil.rmtree(temporary)
        except OSError as exc:
            raise PluginError("uninstall_cleanup_failed", f"插件清理未完成，请检查保留目录 {temporary}") from exc
        return {"id": plugin_id, "uninstalled_versions": [row["version"] for row in versions], "source_deleted": False}
