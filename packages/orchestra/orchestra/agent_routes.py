"""服务主机上的原生客户端接线。浏览器只选择客户端，不提供文件、命令、模型或 URL。"""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import stat
import uuid
from copy import deepcopy
from pathlib import Path

import tomlkit

from . import client_settings, service
from .codex_session import gateway_provider
from .config import ConfigError
from .core.candidates import outbound_for
from .providers import PROTOCOL_ANTHROPIC, PROTOCOL_RESPONSES

CLIENTS = {"claude-code": "claude", "codex": "codex"}


def _detected():
    dirs = [p for p in os.get_exec_path() if os.path.isabs(p)]
    dirs.extend(
        str(Path.home() / name) for name in (".local/bin", ".npm-global/bin", ".bun/bin", ".opencode/bin")
    )
    return {
        client
        for client, command in {**CLIENTS, "dsh": "dsh", "opencode": "opencode", "gemini": "gemini"}.items()
        if shutil.which(command, path=os.pathsep.join(dirs))
    }


def _ready(cfg, client):
    def supports(role, protocol):
        alias = cfg.aliases.get(role)
        return alias and any(outbound_for(cfg.providers[pid], protocol) for pid, _ in alias.targets)

    if client == "codex":
        return supports("agentos-superior", PROTOCOL_RESPONSES)
    return all(
        supports(role, PROTOCOL_ANTHROPIC)
        or (cfg.settings.get("native_claude_bridge") and cfg.model_pools.get(role))
        for role in ("agentos-superior", "agentos-subordinate")
    )


def _read(path):
    service._regular(path)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > 4 * 1024 * 1024:
            raise ValueError("接入配置须为当前用户的普通文件，最大 4 MiB")
        return stream.read().decode()


def _parse(text, claude):
    def unique(items):
        doc = dict(items)
        if len(doc) != len(items):
            raise ValueError("JSON 键重复")
        return doc

    try:
        if claude:
            doc = {} if text is None else json.loads(text, object_pairs_hook=unique)
        else:
            doc = tomlkit.parse(text or "")
    except (ValueError, tomlkit.exceptions.TOMLKitError):
        raise ValueError("配置格式无效或有重复键，请先修复原文件") from None
    if not isinstance(doc, dict):
        raise ConfigError("客户端配置不是对象")
    return doc


def _json(doc):
    return json.dumps(doc, ensure_ascii=False, indent=2) + "\n"


def _fields(claude, state):
    if claude:
        return (
            ("apiKeyHelper", "customHeadersHelper"),
            "env",
            tuple(client_settings.merged_settings({}, state)["env"]),
        )
    return ("model_provider", "model"), "model_providers", ("orchestra",)


def _project(doc, fields):
    keys, section, nested = fields
    table = doc.get(section, {})
    if not isinstance(table, dict):
        raise ConfigError(f"{section} 必须为配置表")
    return {**{k: doc[k] for k in keys if k in doc}, section: {k: table[k] for k in nested if k in table}}


def _restore(doc, original, fields):
    keys, section, nested = fields
    for table, prior, names in ((doc, original, keys), (doc[section], original.get(section, {}), nested)):
        for name in names:
            if name in prior:
                table[name] = prior[name]
            else:
                del table[name]
    if not doc[section] and section not in original:
        del doc[section]
    return doc


def _binding(home, client):
    return home / f"client-{client}.json"


def _prepare(home, state, client, path, remove, automatic):
    claude = client == "claude-code"
    marker = _binding(home, client)
    raw = _read(marker)
    saved = _parse(raw, True)
    if automatic and saved.get("disabled"):
        return {"status": "skipped", "reason": "user_unbound", "changed": False}, None
    old = _read(path)
    doc = _parse(old, claude)
    fields = _fields(claude, state)
    url = f"http://127.0.0.1:{state['port']}"
    report = {
        "status": "planned",
        "path": str(path),
        "url": url,
        "client": client,
        "fields": [*fields[0], *(fields[1] + "." + k for k in fields[2])],
        "changed": True,
    }
    if saved.get("active"):
        if saved.get("path") != str(path) or _project(doc, fields) != saved.get("owned"):
            raise ValueError("接入路径或路由字段已修改，请核对私有备份；未覆盖当前设置")
        if not remove:
            if saved.get("url") != url:
                raise ValueError("端点已变化，请先撤销旧接入")
            return report | {"status": "bound", "changed": False}, None
        name = saved.get("backup")
        if "backup" not in saved or (
            name is not None and (not isinstance(name, str) or not name or Path(name).name != name)
        ):
            raise ValueError("备份路径不合法")
        before = _read(home / "backups" / name) if name else None
        if name and before is None:
            raise ValueError("找不到原始备份，保留当前配置")
        original = _parse(before, claude)
        updated = _restore(doc, original, fields)
        new = _json(updated) if claude else tomlkit.dumps(updated)
        if (claude and updated == original) or (not claude and before is None and not new.strip()):
            new = before
        receipt: dict = {"disabled": True}
    elif remove:
        raise ValueError("没有本实例可撤销的接入记录")
    else:
        if claude:
            updated = client_settings.merged_settings(doc, state)
        else:
            updated = deepcopy(doc)
            providers = updated.setdefault("model_providers", {})
            if not isinstance(providers, dict) or "orchestra" in providers:
                raise ValueError("已有同名 Codex provider 或配置表无效，不会接管")
            updated["model_provider"] = "orchestra"
            updated["model"] = "agentos-superior"
            updated["model_providers"]["orchestra"] = gateway_provider(url)
        if updated == doc:
            return report | {"status": "bound", "changed": False}, None
        new = _json(updated) if claude else tomlkit.dumps(updated)
        receipt = {"active": True, "path": str(path), "url": url, "owned": _project(updated, fields)}
    if new is not None:
        parsed = _parse(new, claude)
        # TOML 文档中的注释和表位置不属于配置值；对比解析后的原生数据。
        if (parsed if claude else parsed.unwrap()) != (updated if claude else updated.unwrap()):
            raise ValueError("配置回读不一致，已停止写入")
    return report, (marker, raw, old, new, receipt)


def change(home, state, client, *, remove, apply, automatic=False):
    path = (
        client_settings.settings_path(state)
        if client == "claude-code"
        else Path(os.getenv("CODEX_HOME") or Path.home() / ".codex").expanduser().absolute() / "config.toml"
    )

    def plan():
        return _prepare(home, state, client, path, remove, automatic)

    report, edits = plan()
    if not apply or not edits:
        return report
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = path.parent / "orchestra-settings.lock"
    service._regular(lock)
    with os.fdopen(os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "r+") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        report, edits = plan()
        if not edits:
            return report
        marker, raw, old, new, receipt = edits
        backup = None
        if old is not None:
            directory = home / "backups"
            service._regular(directory)
            directory.mkdir(mode=0o700, exist_ok=True)
            backup = directory / (
                CLIENTS[client]
                + "-settings-"
                + uuid.uuid4().hex
                + (".json" if client == "claude-code" else ".toml")
            )
            service._atomic_write(backup, old)
            report["backup"] = str(backup)
        if not remove:
            receipt["backup"] = backup.name if backup else None
        if _read(path) != old or _read(marker) != raw:
            raise ValueError("配置已并发修改；保留当前文件，请重新预览")
        if new is None:
            path.unlink()
        else:
            service._atomic_write(path, new)
        try:
            service._atomic_write(marker, _json(receipt))
        except OSError:
            if _read(path) != new:
                raise ValueError("记录失败且客户端又有改动，请核对私有备份") from None
            if old is None:
                path.unlink()
            else:
                service._atomic_write(path, old)
            raise
        return report | {"status": "removed" if remove else "bound"}


def manage(cfg, port, client=None, *, home, remove=False, apply=False):
    state = service._state(home)
    if not state or state["port"] != port or state["config"] != str(cfg.source_path):
        raise ValueError("请从已登记实例的本机端口打开控制台")
    if client_settings.client_mode(state) not in ("local", "manual"):
        raise ValueError("仅服务模式不写客户端。请在服务主机运行 orchestra deploy --mode manual 后重新检测")
    detected = _detected()
    if client is None:
        agents = []
        for name in sorted(detected | set(CLIENTS)):
            managed = name in CLIENTS and bool(_parse(_read(_binding(home, name)), True).get("active"))
            if managed or name in detected:
                agents.append(
                    {
                        "client": name,
                        "managed": managed,
                        "installed": name in detected,
                        "supported": name in CLIENTS,
                        "ready": bool(name in CLIENTS and _ready(cfg, name)),
                    }
                )
        return {"agents": agents}
    if client not in CLIENTS or (not remove and (client not in detected or not _ready(cfg, client))):
        raise ValueError("未检测到客户端或运行中的角色池不支持目标协议，请检查后刷新")
    return change(home, state, client, remove=remove, apply=apply)
