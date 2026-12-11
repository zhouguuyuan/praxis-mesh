"""OMC role configuration entry point for Super/Sub architecture."""
from __future__ import annotations
import argparse, hashlib, json, os, sys, tempfile, time, uuid
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

CANONICAL_TEAM_SUPER = ["planner", "analyst", "architect", "critic", "code-reviewer", "security-reviewer"]
CANONICAL_TEAM_SUB = [
    "executor", "debugger", "test-engineer", "designer", "writer",
    "code-simplifier", "explore", "document-specialist",
]
AGENTS_SUB = [
    "executor", "debugger", "testEngineer", "designer", "writer", "qaTester",
    "scientist", "tracer", "gitMaster", "codeSimplifier", "explore", "documentSpecialist",
]
AGENTS_SUPER = [
    "analyst", "planner", "architect", "critic", "codeReviewer", "securityReviewer", "verifier",
]
TARGET_ROUTING = {
    "tierModels": {"LOW": "agentos-subordinate", "MEDIUM": "agentos-subordinate", "HIGH": "agentos-superior"},
    "escalationEnabled": False, "maxEscalations": 0, "forceInherit": False,
}

TARGET_MODEL_ENV = {
    "ANTHROPIC_DEFAULT_HAIKU_MODEL": "agentos-subordinate",
    "ANTHROPIC_DEFAULT_OPUS_MODEL": "agentos-superior",
    "ANTHROPIC_DEFAULT_FABLE_MODEL": "agentos-superior",
    "CLAUDE_CODE_SUBAGENT_MODEL": "agentos-subordinate",
}

EXPECTED_BACKUP_BASENAMES = {
    "settings.json.orig",
    ".omc-config.json.orig",
    "config.jsonc.orig",
}

def sha256_b(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()

def check_symlinks(path: Path) -> None:
    cur = Path(os.path.abspath(path))
    while True:
        if os.path.islink(cur): raise ValueError(f"Symlink rejected: {cur}")
        if cur.parent == cur: break
        cur = cur.parent

def check_no_jsonc_loss(raw: str, path: Path) -> None:
    if any(l.strip().startswith(("//", "/*")) or "*/" in l for l in raw.splitlines()):
        raise ValueError(f"Non-lossy JSONC comments cannot be merged automatically: {path}")

def load_json_strict(path: Path) -> Tuple[Optional[Dict[str, Any]], Optional[bytes], int]:
    check_symlinks(path)
    if not path.exists(): return None, None, 0o600
    if not path.is_file(): raise ValueError(f"Expected regular file at {path}")
    mode = path.stat().st_mode & 0o777
    raw_b = path.read_bytes()
    raw_s = raw_b.decode("utf-8")
    check_no_jsonc_loss(raw_s, path)
    try: data = json.loads(raw_s)
    except Exception as e: raise ValueError(f"Malformed JSON in {path}: {e}") from e
    if not isinstance(data, dict): raise ValueError(f"Expected top-level JSON object in {path}")
    return data, raw_b, mode

def compute_targets(
    s_cur: Dict[str, Any],
    o_cur: Optional[Dict[str, Any]],
    c_cur: Optional[Dict[str, Any]],
    runtime_node_modules: Optional[Path | str] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
    s_new = json.loads(json.dumps(s_cur))
    s_env = s_new.setdefault("env", {})
    if not isinstance(s_env, dict):
        raise ValueError("settings.json 'env' must be a dictionary")
    s_env["OMC_ROUTING_FORCE_INHERIT"] = "false"
    s_env.update(TARGET_MODEL_ENV)

    if runtime_node_modules:
        p_modules = Path(runtime_node_modules).resolve()
        if not p_modules.exists() or not p_modules.is_dir():
            raise FileNotFoundError(f"Runtime node_modules directory does not exist: {p_modules}")
        target_path = str(p_modules)
        cur_node_path = s_env.get("NODE_PATH")
        if cur_node_path is None or not isinstance(cur_node_path, str) or not cur_node_path:
            s_env["NODE_PATH"] = target_path
        else:
            entries = [e for e in cur_node_path.split(os.pathsep) if e]
            if target_path not in entries:
                entries.append(target_path)
            s_env["NODE_PATH"] = os.pathsep.join(entries)

    o_new = json.loads(json.dumps(o_cur or {}))
    o_new["claudeMdEnabled"] = False
    o_routing = o_new.setdefault("routing", {})
    if not isinstance(o_routing, dict):
        raise ValueError(".omc-config.json 'routing' must be a dictionary")
    o_routing["forceInherit"] = False

    c_new = json.loads(json.dumps(c_cur or {}))
    agents = c_new.setdefault("agents", {})
    if not isinstance(agents, dict):
        raise ValueError("config.jsonc 'agents' must be a dictionary")
    for a in AGENTS_SUB:
        agent_cfg = agents.setdefault(a, {})
        if not isinstance(agent_cfg, dict):
            agent_cfg = {}
            agents[a] = agent_cfg
        agent_cfg["model"] = "haiku"
    for a in AGENTS_SUPER:
        agent_cfg = agents.setdefault(a, {})
        if not isinstance(agent_cfg, dict):
            agent_cfg = {}
            agents[a] = agent_cfg
        agent_cfg["model"] = "opus"

    c_routing = c_new.setdefault("routing", {})
    if not isinstance(c_routing, dict):
        c_routing = {}
        c_new["routing"] = c_routing
    c_routing.update(TARGET_ROUTING)

    team = c_new.setdefault("team", {})
    if not isinstance(team, dict):
        team = {}
        c_new["team"] = team
    rr = team.setdefault("roleRouting", {})
    if not isinstance(rr, dict):
        rr = {}
        team["roleRouting"] = rr

    for r in CANONICAL_TEAM_SUB:
        role_cfg = rr.setdefault(r, {})
        if not isinstance(role_cfg, dict):
            role_cfg = {}
            rr[r] = role_cfg
        role_cfg["model"] = "haiku"
        role_cfg["provider"] = "claude"
    for r in CANONICAL_TEAM_SUPER:
        role_cfg = rr.setdefault(r, {})
        if not isinstance(role_cfg, dict):
            role_cfg = {}
            rr[r] = role_cfg
        role_cfg["model"] = "opus"
        role_cfg["provider"] = "claude"

    orch = rr.setdefault("orchestrator", {})
    if not isinstance(orch, dict):
        orch = {}
        rr["orchestrator"] = orch
    orch["model"] = "inherit"

    return s_new, o_new, c_new

def check_status(
    settings_file: Path,
    omc_conf_file: Path,
    jsonc_file: Path,
    runtime_node_modules: Optional[Path | str] = None,
) -> Tuple[bool, list[str]]:
    reasons: list[str] = []
    if not settings_file.exists(): return False, ["settings.json missing"]
    try:
        s_data, _, _ = load_json_strict(settings_file)
        o_data, _, _ = load_json_strict(omc_conf_file)
        c_data, _, _ = load_json_strict(jsonc_file)
    except Exception as e: return False, [f"Error loading configs: {e}"]

    assert s_data is not None
    s_env = s_data.get("env")
    if not isinstance(s_env, dict) or s_env.get("OMC_ROUTING_FORCE_INHERIT") != "false":
        reasons.append("settings.json: env.OMC_ROUTING_FORCE_INHERIT != 'false'")

    for k, expected_v in TARGET_MODEL_ENV.items():
        if not isinstance(s_env, dict) or s_env.get(k) != expected_v:
            reasons.append(f"settings.json: env.{k} != '{expected_v}' (run with --apply to fix)")

    if runtime_node_modules:
        p_modules = Path(runtime_node_modules).resolve()
        if not p_modules.exists() or not p_modules.is_dir():
            reasons.append("runtime_node_modules directory does not exist")
        else:
            target_path = str(p_modules)
            node_path = s_env.get("NODE_PATH") if isinstance(s_env, dict) else None
            if not isinstance(node_path, str):
                reasons.append("settings.json: env.NODE_PATH is not set or not a string")
            else:
                entries = [e for e in node_path.split(os.pathsep) if e]
                if target_path not in entries:
                    reasons.append("settings.json: env.NODE_PATH does not contain runtime-node-modules")

    if o_data is None: reasons.append(".omc-config.json: missing")
    else:
        if o_data.get("claudeMdEnabled") is not False: reasons.append(".omc-config.json: claudeMdEnabled is not false")
        o_routing = o_data.get("routing")
        if not isinstance(o_routing, dict) or o_routing.get("forceInherit") is not False:
            reasons.append(".omc-config.json: routing.forceInherit != false")

    if c_data is None: reasons.append("config.jsonc: missing")
    else:
        agents = c_data.get("agents")
        if not isinstance(agents, dict):
            reasons.append("config.jsonc: agents is not a dict")
        else:
            for a in AGENTS_SUB:
                cfg = agents.get(a)
                if not isinstance(cfg, dict) or cfg.get("model") != "haiku":
                    reasons.append(f"config.jsonc: agent {a}.model != haiku")
            for a in AGENTS_SUPER:
                cfg = agents.get(a)
                if not isinstance(cfg, dict) or cfg.get("model") != "opus":
                    reasons.append(f"config.jsonc: agent {a}.model != opus")

        r = c_data.get("routing")
        if not isinstance(r, dict):
            reasons.append("config.jsonc: routing is not a dict")
        else:
            for k, v in TARGET_ROUTING.items():
                if r.get(k) != v: reasons.append(f"config.jsonc: routing.{k} != {v}")

        team = c_data.get("team")
        rr = team.get("roleRouting") if isinstance(team, dict) else None
        if not isinstance(rr, dict):
            reasons.append("config.jsonc: team.roleRouting is not a dict")
        else:
            for role in CANONICAL_TEAM_SUB:
                cfg = rr.get(role)
                if not isinstance(cfg, dict) or cfg.get("model") != "haiku" or cfg.get("provider") != "claude":
                    reasons.append(f"config.jsonc: team.roleRouting.{role} != haiku/claude")
            for role in CANONICAL_TEAM_SUPER:
                cfg = rr.get(role)
                if not isinstance(cfg, dict) or cfg.get("model") != "opus" or cfg.get("provider") != "claude":
                    reasons.append(f"config.jsonc: team.roleRouting.{role} != opus/claude")
            orch = rr.get("orchestrator")
            if not isinstance(orch, dict) or orch.get("model") != "inherit":
                reasons.append("config.jsonc: team.roleRouting.orchestrator.model != inherit")

    return (len(reasons) == 0, reasons)

def atomic_replace_file(p: Path, new_bytes: bytes, orig_mode: int, orig_bytes: Optional[bytes]) -> None:
    check_symlinks(p)
    p.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    check_symlinks(p.parent)

    # CAS check right before replacement
    if orig_bytes is None:
        if p.exists():
            raise RuntimeError(f"CAS violation: target {p} was created concurrently")
    else:
        if not p.exists():
            raise RuntimeError(f"CAS violation: target {p} was deleted concurrently")
        cur_bytes = p.read_bytes()
        if cur_bytes != orig_bytes:
            raise RuntimeError(f"CAS violation: target {p} was modified concurrently")

    # Write to temporary file in same directory with 0600 mode
    fd, tmp_path_str = tempfile.mkstemp(dir=str(p.parent), prefix=".tmp_omc_")
    tmp_p = Path(tmp_path_str)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(new_bytes)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_p, p)
        try:
            os.chmod(p, orig_mode)
        except Exception:
            pass
    except Exception:
        if tmp_p.exists():
            try: tmp_p.unlink()
            except Exception: pass
        raise

def apply_configs(
    config_home: Path,
    omc_config_dir: Path,
    dry_run: bool = True,
    runtime_node_modules: Optional[Path | str] = None,
) -> Dict[str, Any]:
    s_file, o_file, c_file = config_home / "settings.json", config_home / ".omc-config.json", omc_config_dir / "config.jsonc"
    if not s_file.exists(): raise FileNotFoundError(f"settings.json must already exist: {s_file}")

    s_cur, s_b, s_mode = load_json_strict(s_file)
    assert s_cur is not None
    o_cur, o_b, o_mode = load_json_strict(o_file)
    c_cur, c_b, c_mode = load_json_strict(c_file)
    s_new, o_new, c_new = compute_targets(s_cur, o_cur, c_cur, runtime_node_modules=runtime_node_modules)

    s_new_bytes = json.dumps(s_new, indent=2).encode("utf-8") + b"\n"
    o_new_bytes = json.dumps(o_new, indent=2).encode("utf-8") + b"\n"
    c_new_bytes = json.dumps(c_new, indent=2).encode("utf-8") + b"\n"

    # Check idempotency: if all 3 configurations produce identical bytes to what is currently on disk
    if s_b == s_new_bytes and o_b == o_new_bytes and c_b == c_new_bytes:
        return {"dry_run": dry_run, "idempotent": True, "files": [str(s_file), str(o_file), str(c_file)]}

    plan = {
        str(s_file): (s_new_bytes, s_b, s_mode, s_file),
        str(o_file): (o_new_bytes, o_b, o_mode, o_file),
        str(c_file): (c_new_bytes, c_b, c_mode, c_file),
    }

    if dry_run:
        print("[DRY-RUN] Target configs ready.")
        return {"dry_run": True, "files": list(plan.keys())}

    b_id = f"backup_{int(time.time()*1000)}_{uuid.uuid4().hex[:8]}"
    b_dir = config_home / "AgentOS" / ".deployment" / "omc-setup" / b_id
    check_symlinks(b_dir.parent)
    os.makedirs(b_dir, mode=0o700, exist_ok=False)
    check_symlinks(b_dir)

    manifest: Dict[str, Any] = {"id": b_id, "files": {}}
    for path_str, (new_bytes, orig_bytes, orig_mode, p) in plan.items():
        rel_b = f"{p.name}.orig"
        b_path, orig_sha = b_dir / rel_b, None
        if orig_bytes is not None:
            orig_sha = sha256_b(orig_bytes)
            # Write backup with tempfile and sync
            b_path.write_bytes(orig_bytes)
            os.chmod(b_path, 0o600)
        manifest["files"][path_str] = {
            "existed": orig_bytes is not None,
            "backup_file": rel_b if orig_bytes is not None else None,
            "orig_sha256": orig_sha,
            "new_sha256": sha256_b(new_bytes),
            "mode": orig_mode,
        }

    man_p = b_dir / "manifest.json"
    man_p.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    os.chmod(man_p, 0o600)

    # All backups and manifest safely on disk. Now atomic replace each target file with CAS.
    for path_str, (new_bytes, orig_bytes, orig_mode, p) in plan.items():
        atomic_replace_file(p, new_bytes, orig_mode, orig_bytes)

    print(f"Applied OMC configuration. Backup saved at: {b_dir}")
    return {"dry_run": False, "backup_dir": str(b_dir), "manifest": manifest}

def rollback(backup_dir: Path, config_home: Path, omc_config_dir: Path) -> None:
    check_symlinks(backup_dir)
    if not backup_dir.is_dir():
        raise ValueError(f"Backup directory does not exist or is not a directory: {backup_dir}")

    man_p = backup_dir / "manifest.json"
    check_symlinks(man_p)
    if not man_p.exists() or not man_p.is_file():
        raise FileNotFoundError(f"Manifest not found in {backup_dir}")

    try:
        manifest = json.loads(man_p.read_text(encoding="utf-8"))
    except Exception as e:
        raise ValueError(f"Malformed manifest JSON: {e}") from e

    if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), dict):
        raise ValueError("Invalid manifest structure")

    # 1. 验证所有manifest目标键的集合完全等于3个声明文件路径
    s_file = config_home / "settings.json"
    o_file = config_home / ".omc-config.json"
    c_file = omc_config_dir / "config.jsonc"
    expected_target_keys = {str(s_file), str(o_file), str(c_file)}

    actual_target_keys = set(manifest["files"].keys())
    if actual_target_keys != expected_target_keys:
        raise ValueError(f"Manifest target paths mismatch. Expected {expected_target_keys}, got {actual_target_keys}")

    # Pre-validation pass: check all files, backup files, hashes, symlinks, drift
    # "当前3文件都必须存在且hash=new_sha256，即使原不存在的目标现在缺失也作漂移，全部检查后才恢复。"
    backup_payloads: Dict[str, bytes] = {}
    for path_str in expected_target_keys:
        meta = manifest["files"][path_str]
        p = Path(path_str)
        check_symlinks(p)

        # 当前3文件都必须存在且hash=new_sha256
        if not p.exists() or not p.is_file():
            raise RuntimeError(f"Drift: Expected file {p} does not exist or is not a regular file.")
        cur_sha = sha256_b(p.read_bytes())
        if cur_sha != meta.get("new_sha256"):
            raise RuntimeError(f"Drift rejected: {p} hash {cur_sha} != expected {meta.get('new_sha256')}")

        if meta.get("existed"):
            b_file = meta.get("backup_file")
            if not isinstance(b_file, str) or b_file not in EXPECTED_BACKUP_BASENAMES:
                raise ValueError(f"Invalid or untrusted backup_file name: {b_file}")
            b_path = backup_dir / b_file
            check_symlinks(b_path)
            if not b_path.exists() or not b_path.is_file():
                raise ValueError(f"Backup file does not exist or is not a regular file: {b_path}")
            b_bytes = b_path.read_bytes()
            if sha256_b(b_bytes) != meta.get("orig_sha256"):
                raise ValueError(f"Backup file hash corrupted for {b_path}")
            backup_payloads[path_str] = b_bytes

    # All checks passed, execute rollback restoration safely
    for path_str, meta in manifest["files"].items():
        p = Path(path_str)
        orig_mode = meta.get("mode", 0o600)
        if meta["existed"]:
            cur_bytes = p.read_bytes()
            atomic_replace_file(p, backup_payloads[path_str], orig_mode, cur_bytes)
        else:
            resolved = p.resolve()
            if resolved in {o_file.resolve(), c_file.resolve()}:
                p.unlink()

    print("Rollback completed successfully.")

def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="OMC Super/Sub Setup")
    parser.add_argument("--config-home", default=str(Path.home() / ".claude"), help="Path to .claude home")
    parser.add_argument("--omc-config-dir", default=str(Path.home() / ".config" / "claude-omc"), help="Path to OMC config dir")
    parser.add_argument("--runtime-node-modules", metavar="PATH", default=None, help="Path to runtime node_modules directory to append to settings.env.NODE_PATH")
    parser.add_argument("--apply", action="store_true", help="Apply OMC configurations")
    parser.add_argument("--status", action="store_true", help="Check status against target")
    parser.add_argument("--rollback", metavar="BACKUP_DIR", help="Rollback using backup directory")

    args = parser.parse_args(argv)
    c_home, omc_dir = Path(args.config_home).resolve(), Path(args.omc_config_dir).resolve()
    if args.rollback:
        rollback(Path(args.rollback).resolve(), c_home, omc_dir)
        return 0

    s_file, o_file, c_file = c_home / "settings.json", c_home / ".omc-config.json", omc_dir / "config.jsonc"
    if args.status:
        ok, reasons = check_status(s_file, o_file, c_file, runtime_node_modules=args.runtime_node_modules)
        if ok:
            print("STATUS: OK (all OMC configurations satisfied)")
            return 0
        print("STATUS: NON-COMPLIANT")
        for r in reasons: print(f" - {r}")
        return 1

    apply_configs(c_home, omc_dir, dry_run=not args.apply, runtime_node_modules=args.runtime_node_modules)
    return 0

if __name__ == "__main__":
    sys.exit(main())
