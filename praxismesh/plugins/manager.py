"""Single plugin lifecycle service; Core/CLI/API consume public methods, not internal databases."""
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
            raise PluginError("unsafe_state", "Plugin state path must not contain symbolic links")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not path.is_dir():
        raise PluginError("unsafe_state", "Plugin state path is not a directory")


class Registry:
    """Pinned-source plugin index data; an index is not a trusted signature, permission approval or execution authorization."""

    def __init__(self, document: dict):
        if (not isinstance(document, dict) or document.keys() != {"schema", "plugins"}
                or document["schema"] != "agentos.plugin-index/1"
                or not isinstance(document["plugins"], list) or len(document["plugins"]) > 256):
            raise PluginError("invalid_registry", "Unsupported plugin index schema")
        self._entries = {}
        for entry in document["plugins"]:
            required = {"id", "repository", "revision", "version", "description"}
            if (not isinstance(entry, dict) or not required <= entry.keys()
                    or entry.keys() - (required | {"subdirectory"})):
                raise PluginError("invalid_registry", "Index entries must be complete; subdirectory is the only optional field")
            if "subdirectory" in entry:
                if not isinstance(entry["subdirectory"], str):
                    raise PluginError("invalid_subdirectory", "Index subdirectory must be a relative directory string")
                package_subdirectory(entry["subdirectory"])
            key = identifier(entry["id"])
            if key in self._entries or not isinstance(entry["description"], str) or len(entry["description"]) > 2000:
                raise PluginError("invalid_registry", "Duplicate index entry or invalid description")
            github_source(entry["repository"], entry["revision"])
            self._entries[key] = {**entry, "version": version(entry["version"])}

    @classmethod
    def read(cls, path: str | Path):
        with Path(path).open("rb") as stream:
            raw = stream.read(256 * 1024 + 1)
        if len(raw) > 256 * 1024:
            raise PluginError("invalid_registry", "Index exceeds 256 KiB")
        try:
            return cls(json.loads(raw))
        except (ValueError, UnicodeError) as exc:
            if isinstance(exc, PluginError):
                raise
            raise PluginError("invalid_registry", "Index is not valid JSON") from exc

    def entries(self) -> list[dict]:
        return [deepcopy(row) for _, row in sorted(self._entries.items())]

    def get(self, plugin_id: str) -> dict:
        if plugin_id not in self._entries:
            raise PluginError("not_found", "Plugin is not in this index")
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
        for path in (self.root, self.packages, self.staging):
            _safe_directory(path)
        self.database = self.root / "registry.sqlite3"
        if self.database.is_symlink():
            raise PluginError("unsafe_state", "Plugin registry database must not be a symbolic link")
        self.sdk = sdk or PluginSDK()
        # Only trusted hosts explicitly inject sandboxes; manifests, profiles and permission selections cannot enable executors.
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
                raise PluginError("unsafe_state", "Plugin snapshot path must not be a symbolic link")
        return path

    def _load(self, conn, plugin_id: str, selected_version: str | None = None):
        identifier(plugin_id)
        row = conn.execute("SELECT * FROM plugins WHERE id=?", (plugin_id,)).fetchone()
        if row is None:
            raise PluginError("not_found", f"Plugin {plugin_id!r} is not installed")
        selected_version = selected_version or row["selected_version"]
        installed = conn.execute("SELECT * FROM versions WHERE id=? AND version=?", (plugin_id, selected_version)).fetchone()
        if installed is None:
            raise PluginError("not_found", "Requested plugin version is not installed")
        manifest = Manifest.from_json(json.loads(installed["manifest_json"]))
        return row, installed, manifest

    def _support(self, extension, permissions=()):
        if extension.kind == "process" and self.sandbox is not None:
            if "network" in permissions:
                return {"supported": False, "reason": "Single-process sandbox provides no network and cannot share host networking"}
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
            raise PluginError("manifest_missing", f"Package root must contain {MANIFEST_FILE}")
        with manifest_path.open("rb") as stream:
            manifest = Manifest.parse(stream.read(64 * 1024 + 1))
        if expected_id is not None and manifest.id != expected_id:
            raise PluginError("identity_mismatch", "Manifest id differs from index entry")
        if expected_version is not None and manifest.version != version(expected_version):
            raise PluginError("version_mismatch", "Manifest version differs from the explicitly requested version")
        if not manifest.compatible(self.platform_version):
            raise PluginError("incompatible", f"Plugin requires PraxisMesh {manifest.requires_praxismesh}; current version is {self.platform_version}")
        target = self._slot(manifest.id, manifest.version)
        moved = False
        try:
            with self._transaction() as conn:
                if conn.execute("SELECT 1 FROM versions WHERE id=? AND version=?", (manifest.id, manifest.version)).fetchone():
                    raise PluginError("already_installed", "This version is already installed; same-version snapshots will not be overwritten")
                if target.exists():
                    raise PluginError("unregistered_snapshot", "Target snapshot exists but is unregistered; original retained without overwrite")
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
        # Each download/extraction gets a new directory; authored Python/scripts stay in source, never launching interpreters from downloads.
        with tempfile.TemporaryDirectory(prefix="github-", dir=self.staging) as temporary:
            root = Path(temporary)
            data = (downloader(url, self.limits.max_download_bytes) if downloader else
                    fetch_github(url, self.limits.max_download_bytes, proxy=network_proxy))
            if not isinstance(data, bytes) or len(data) > self.limits.max_download_bytes:
                raise PluginError("download_limit", "Downloader returned no archive bytes within budget")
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
            raise PluginError("source_mismatch", "Index installation cannot override the entry-bound subdirectory")
        return self.install_github(row["repository"], row["revision"], expected_id=row["id"],
                                   expected_version=row["version"], subdirectory=row.get("subdirectory"), **kwargs)

    def _can_enable(self, manifest: Manifest, grants: frozenset[str]):
        if not manifest.compatible(self.platform_version):
            raise PluginError("incompatible", "Plugin is incompatible with the current platform version")
        if not set(manifest.permissions) <= grants:
            raise PluginError("permission_required", "Plugin requests permissions not explicitly granted; they will not be authorized automatically")
        for extension in manifest.extensions:
            support = self._support(extension, manifest.permissions)
            if not support["supported"]:
                raise UnsupportedPlugin(support["reason"])

    def enable(self, plugin_id: str, *, granted_permissions=()) -> dict:
        explicit = _permissions(granted_permissions)
        with self._transaction() as conn:
            row, _, manifest = self._load(conn, plugin_id)
            if not explicit <= set(manifest.permissions):
                raise PluginError("invalid_permission", "Cannot grant permissions absent from the manifest")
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
                raise PluginError("deployment_conflict", "Deployed plugins require activate-version to confirm service stop, configuration reuse and failure recovery")
            if not manifest.compatible(self.platform_version):
                raise PluginError("incompatible", "Target version is incompatible with the current platform")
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
                raise PluginError("disabled", "Plugin is disabled")
            grants = _permissions(json.loads(row["grants_json"])) & set(manifest.permissions)
            self._can_enable(manifest, grants)
            extension = next((item for item in manifest.extensions if item.id == extension_id), None)
            if extension is None:
                raise PluginError("not_found", "Plugin does not provide this extension")
        arguments = {} if arguments is None else arguments
        if not isinstance(arguments, dict):
            raise PluginError("invalid_data", "Plugin arguments must be an object")
        invocation = Invocation(manifest.id, manifest.version, extension, _data(arguments), frozenset(grants))
        if extension.kind == "process":
            result = await self.sandbox.invoke(invocation, self._slot(manifest.id, manifest.version),
                                               workspace=workspace, workspace_access=workspace_access,
                                               protected=(self.root.parent,))
        else:
            if workspace is not None:
                raise PluginError("invalid_access", "workspace mount parameters apply only to explicit process sandboxes")
            result = await self.sdk.invoke(invocation, host)
        return {"plugin_id": manifest.id, "version": manifest.version, "extension_id": extension.id,
                "instruction_priority": "data_only", "result": result}

    def apply_profile(self, name: str, *, custom: list[str] | None = None) -> dict:
        if not isinstance(name, str) or name.lower() not in PROFILES:
            raise PluginError("invalid_profile", "Profile must be Minimal/Developer/Team/Researcher/Automation/Custom")
        name = name.lower()
        if (name == "custom" and (not isinstance(custom, list) or any(not isinstance(item, str) for item in custom)
                                  or len(set(custom)) != len(custom))):
            raise PluginError("invalid_profile", "Custom requires an explicit array of unique plugin IDs")
        if name != "custom" and custom is not None:
            raise PluginError("invalid_profile", "Only Custom accepts a custom plugin list")
        result = {"profile": name, "enabled": [], "disabled": [], "blocked": []}
        with self._transaction() as conn:
            ids = [row["id"] for row in conn.execute("SELECT id FROM plugins ORDER BY id").fetchall()]
            if name == "custom" and not set(custom) <= set(ids):
                raise PluginError("not_found", "Custom contains uninstalled plugins")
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
        # Verify actual targets and ownership before moving snapshots into private temporary storage; restore on transaction failure without touching original source.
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
                            raise PluginError("ownership_unknown", "Snapshot is absent or ownership unknown; deletion refused")
                        try:
                            owner = json.loads(marker.read_text())
                        except (ValueError, OSError) as exc:
                            raise PluginError("ownership_unknown", "Installation ownership record is unreadable; deletion refused") from exc
                        if owner != {"schema": 1, "id": plugin_id, "version": row["version"]}:
                            raise PluginError("ownership_unknown", "Installation ownership record mismatched; deletion refused")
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
                            raise OSError("Original location is occupied by other content")
                        if trash.exists():
                            os.rename(trash, path)
                    except OSError as exc:
                        recovery_errors.append(type(exc).__name__)
                if recovery_errors:
                    raise PluginError("uninstall_recovery_required", f"Recovery blocked; snapshot retained at {temporary}; never delete automatically")
                shutil.rmtree(temporary)
                raise
            # Reclaim only snapshots actually moved by this method; preserve residual locations on failure and never report unknown cleanup as success.
            shutil.rmtree(temporary)
        except OSError as exc:
            raise PluginError("uninstall_cleanup_failed", f"Plugin cleanup incomplete; inspect retained directory {temporary}") from exc
        return {"id": plugin_id, "uninstalled_versions": [row["version"] for row in versions], "source_deleted": False}
