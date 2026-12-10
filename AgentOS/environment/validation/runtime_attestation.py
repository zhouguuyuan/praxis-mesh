"""运行时加载取证：**用一次真实客户端会话的 debug 日志**回答「客户端到底加载了什么」。

⭐ 为什么需要它（用户设计 §7）：`environment validate` 只能证明「文件在盘上、JSON 合法」，
而那从来不是「客户端已加载」。此前 `runtime_validation` 在各模块里恒为 `UNKNOWN`——
一个没有任何 producer 的必填字段（`~/.claude/CLAUDE.md` §6：只造闸不造 producer 是缺陷）。
本模块补的就是那个 producer。

⭐ 三态纪律（⛔ 不得塌并）：
- `LOADED`      —— 日志里有该事实**且**与盘上声明一致；
- `MISMATCH` / `NOT_LOADED` —— 日志里有相反证据；
- `UNRESOLVED` —— 日志里**没有这一行**。⛔ 绝不等于「没加载」：
  事件没触发、日志级别不够、客户端版本换了行格式，都会让行消失。

⭐ 日志语法（2026-10-27 实测 claude 2.1.311，两条命令的原始行）：
```
[DEBUG] Loaded 7 unique skills (7 unconditional, 0 conditional, managed: 0, user: 0, project: 7, ...)
[DEBUG] Hooks: SessionStart:startup [bash /repo/.claude/hooks/agentos-session.sh] finished with status 0 (371ms)
```
客户端换版本改了行格式 ⇒ 本模块退回 `UNRESOLVED`（⛔ 不会静默判绿）。

边界：取证只覆盖**技能数量**与**Hook 是否执行**；指令文件是否进上下文日志不给证据 ⇒ 永远
`UNRESOLVED`，要另找证据（`/context`），⛔ 不得用它推断。

⭐ 取证绑定的是 **源码版本 + 声明面指纹**，不是只看 git HEAD：HEAD 不变但盘上新增/改动了
Skill 或 Hook（未提交）时，`current()` 必须判 `STALE`；工作树脏的取证⛔ 不得静默 `ATTESTED`
（`source_clean=False` ⇒ 最高只到 `PARTIAL` 并带 reason）。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess

from AgentOS.core import persistence
from AgentOS.core.errors import AgentOSError
from AgentOS.core.identity import now
from AgentOS.reality import workspace

SCHEMA = "agentos.environment-runtime-attestation/1"
LOADED, NOT_LOADED, MISMATCH, UNRESOLVED, FAILED = (
    "LOADED", "NOT_LOADED", "MISMATCH", "UNRESOLVED", "FAILED")
ATTESTED, PARTIAL = "ATTESTED", "PARTIAL"

_SKILLS = re.compile(r"Loaded (\d+) unique skills \(([^)]*)\)")
#: 后缀 `:Bash` / `:startup` 是**matcher**（实测：`Hooks: PostToolUse:Bash [...]`）
#: ⇒ ⛔ 只按事件比对会把 `matcher=Edit|Write` 的 Hook 误判成「没跑到」。
_HOOK = re.compile(r"Hooks: ([A-Za-z]+)(?::(\S+))? \[(.+?)\] finished with status (-?\d+)"
                   r"(?: \((\d+)ms\))?")
_CONTEXT = re.compile(r"Hook ([A-Za-z]+) \((.+?)\) provided additionalContext \((\d+) chars\)")


def _normalize(command: str) -> str:
    return " ".join(str(command).split())


def parse_log(text: str) -> dict:
    """从 debug 日志里取事实；日志里没有的维度保持 `None`（⛔ 不补默认值）。"""
    skills = None
    hooks, contexts = [], []
    for line in text.splitlines():
        match = _SKILLS.search(line)
        if match:
            fields = {}
            for part in match.group(2).split(","):
                key, _, value = part.partition(":")
                key, value = key.strip(), value.strip()
                if value.isdigit():
                    fields[key] = int(value)
            skills = {"total": int(match.group(1)), **fields}
            continue
        match = _HOOK.search(line)
        if match:
            hooks.append({"event": match.group(1), "matcher": match.group(2) or "",
                          "command": _normalize(match.group(3)),
                          "status": int(match.group(4)),
                          "ms": int(match.group(5)) if match.group(5) else None})
            continue
        match = _CONTEXT.search(line)
        if match:
            contexts.append({"event": match.group(1), "command": _normalize(match.group(2)),
                             "chars": int(match.group(3))})
    return {"skills": skills, "hooks": hooks, "contexts": contexts}


def _skill_files(project_root: str) -> list[str]:
    base = os.path.join(os.path.abspath(project_root), ".claude", "skills")
    if not os.path.isdir(base):
        return []
    return sorted(os.path.join(name, "SKILL.md") for name in os.listdir(base)
                  if os.path.isfile(os.path.join(base, name, "SKILL.md")))


def declared(project_root: str) -> dict:
    """盘上声明面：多少个项目技能、哪些 Hook 本该在本次会话里执行。"""
    from AgentOS.environment.hooks import hook_registry      # 避免顶层循环导入

    skills_base = os.path.join(os.path.abspath(project_root), ".claude", "skills")
    skill_files = _skill_files(project_root)
    scanned = hook_registry.scan(project_root)
    return {"skills": len(skill_files),
            "skill_files": skill_files,
            "skill_digests": {rel: _sha256_file(os.path.join(skills_base, rel))
                              for rel in skill_files},
            "hooks": [{"event": row["event"], "matcher": str(row.get("matcher") or ""),
                       "command": _normalize(row["command"])}
                      for row in scanned["hooks"]]}


def declaration_fingerprint(declared_facts: dict) -> str:
    """声明面的规范化摘要：技能（路径 + 内容）+ Hook 的 `(event, matcher, command)` 集合。

    只比 git HEAD 会让「HEAD 不变、盘上新增了未提交的 Skill」继续读成 ATTESTED ⇒ 这里把
    **取证时看到的声明面**做成可重算的摘要，`current()` 每次重算比对。
    """
    digests = declared_facts.get("skill_digests") or {}
    canonical = {
        "skills": [[rel, digests.get(rel, "")]
                   for rel in sorted(declared_facts.get("skill_files") or [])],
        "hooks": sorted([row["event"], row["matcher"], row["command"]]
                        for row in declared_facts.get("hooks") or []),
    }
    return hashlib.sha256(json.dumps(canonical, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def _matcher_matches(pattern: str, observed: str) -> bool:
    """settings 里的 matcher 决定「这次工具调用该不该跑到它」。

    空 matcher = 全部匹配；否则 `Edit|Write` 这种写法按备选逐条比，再退到正则全匹配。
    """
    if not pattern:
        return True
    for option in pattern.split("|"):
        option = option.strip()
        if not option:
            continue
        if option == observed:
            return True
        try:
            if re.fullmatch(option, observed or ""):
                return True
        except re.error:
            continue
    return False


def _skills_verdict(parsed: dict, expected: int, project_root: str) -> dict:
    skills = parsed["skills"]
    if not skills:
        return {"state": UNRESOLVED, "expected": expected, "observed": None,
                "reason": "日志里没有 `Loaded N unique skills` 行 ⇒ ⛔ 不能判成未加载；"
                          "可能是日志级别、客户端版本改了行格式，或该会话没有加载技能阶段。"}
    observed = skills.get("project")
    if observed is None:
        return {"state": UNRESOLVED, "expected": expected, "observed": None,
                "reason": "技能行存在但没有 `project:` 计数 ⇒ 无法与盘上技能数比对。"}
    if observed == expected:
        return {"state": LOADED, "expected": expected, "observed": observed,
                "detail": f"客户端加载了 {observed} 个项目技能，与 `.claude/skills/*/SKILL.md` 一致。"}
    return {"state": MISMATCH, "expected": expected, "observed": observed,
            "reason": (f"客户端只加载 {observed} 个项目技能，盘上有 {expected} 个"
                       f"（{os.path.relpath(os.path.join(project_root, '.claude', 'skills'))}）。"
                       "常见原因：frontmatter 缺 name/description、目录层级不对、"
                       "以 `--setting-sources user` 启动。")}


def _hooks_verdict(parsed: dict, declared_hooks: list[dict]) -> dict:
    observed = parsed["hooks"]
    by_event: dict[str, list[dict]] = {}
    for row in observed:
        by_event.setdefault(row["event"], []).append(row)
    loaded, failed, missing, unresolved = [], [], [], []
    for want in declared_hooks:
        label = {"event": want["event"], "matcher": want.get("matcher", ""),
                 "command": want["command"]}
        hit = next((row for row in by_event.get(want["event"]) or ()
                    if row["command"] == want["command"]
                    and _matcher_matches(want.get("matcher", ""), row["matcher"])), None)
        # 「该它上场」= 同事件下确有**匹配 matcher** 的调用发生过
        should_have_run = any(_matcher_matches(want.get("matcher", ""), row["matcher"])
                              for row in by_event.get(want["event"]) or ())
        if hit is None:
            # ⛔ 事件没触发 / 工具没匹配上时，缺席不代表没装上
            (missing if should_have_run else unresolved).append(label)
        elif hit["status"] == 0:
            loaded.append({**label, "ms": hit["ms"]})
        else:
            failed.append({**label, "status": hit["status"]})
    if failed:
        state = FAILED
    elif missing:
        state = NOT_LOADED
    elif loaded and not unresolved:
        state = LOADED
    elif loaded:
        state = PARTIAL
    else:
        state = UNRESOLVED
    return {"state": state, "declared": len(declared_hooks),
            "loaded": loaded, "failed": failed, "not_executed": missing,
            "unresolved": unresolved,
            "observed_events": sorted(by_event),
            "reason": _hooks_reason(state, loaded, failed, missing, unresolved)}


def _hooks_reason(state, loaded, failed, missing, unresolved) -> str:
    if state == LOADED:
        return f"{len(loaded)} 条已声明的 Hook 在真实会话里执行且退出码为 0。"
    if state == FAILED:
        return f"{len(failed)} 条 Hook 执行失败（退出码非 0）⇒ 那道防线等于不存在。"
    if state == NOT_LOADED:
        return (f"{len(missing)} 条 Hook 没执行，但同事件下其它 Hook 执行了 ⇒ "
                "这不是「事件没触发」，是客户端没跑到它。")
    if state == PARTIAL:
        return "部分 Hook 有执行证据；其余所属事件本次会话未触发 ⇒ ⛔ 不判成未加载。"
    return "日志里没有任何 Hook 执行行 ⇒ ⛔ 不能判成未加载。"


def derive(parsed: dict, declared_facts: dict, project_root: str) -> dict:
    skills = _skills_verdict(parsed, declared_facts["skills"], project_root)
    hooks = _hooks_verdict(parsed, declared_facts["hooks"])
    instructions = {
        "state": UNRESOLVED,
        "reason": ("客户端 debug 日志不打印「哪些指令文件进了上下文」⇒ 本模块没有 producer，"
                   "⛔ 不据此推断已加载或未加载。"),
        "how": "在真实会话里读 `/context`（或等价命令）并附上读数，再另行登记。",
    }
    states = {skills["state"], hooks["state"]}
    if FAILED in states or MISMATCH in states or NOT_LOADED in states:
        status = FAILED
    elif skills["state"] == LOADED and hooks["state"] == LOADED:
        status = ATTESTED
    else:
        status = PARTIAL
    return {"status": status, "skills": skills, "hooks": hooks,
            "instructions": instructions}


def _sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _attestation_id(log_sha: str, revision: str, fingerprint: str) -> str:
    """同一 HEAD 上不同声明面（脏树/未提交改动）不得互相覆盖同一条记录。"""
    return "RTA-" + hashlib.sha256(
        f"{log_sha}|{revision}|{fingerprint}".encode()).hexdigest()[:12]


def record(project_root: str, store_root: str, log_path: str, *,
           exit_code: int = 0, command: list[str] | None = None) -> dict:
    """把一次会话日志落成取证记录（⛔ 不改仓库、不改 `.claude/`）。"""
    project_root = os.path.abspath(project_root)
    if not os.path.isfile(log_path):
        raise AgentOSError(
            f"日志不存在：{log_path}"
            "（要取一份就传 `--run`；已有日志就把客户端 `--debug-file` 的路径给它）")
    with open(log_path, encoding="utf-8", errors="replace") as handle:
        text = handle.read()
    log_sha = _sha256_file(log_path)
    revision = workspace.revision(project_root)
    declared_facts = declared(project_root)
    fingerprint = declaration_fingerprint(declared_facts)
    source_clean = workspace.is_clean(project_root)
    verdicts = derive(parse_log(text), declared_facts, project_root)
    if verdicts["status"] == ATTESTED and not source_clean:
        # ⛔ 脏树上的观察对应不到任何提交 ⇒ 不得静默 ATTESTED（fail-closed 到 PARTIAL）。
        verdicts["status"] = PARTIAL
        verdicts["status_reason"] = (
            "取证时工作树不干净（有未提交/未跟踪改动）⇒ 本次观察对应不到任何提交，"
            "不能判成 ATTESTED；提交后重新取证才能给出确定结论。")
    payload = {
        "schema": SCHEMA,
        "attestation_id": _attestation_id(log_sha, revision, fingerprint),
        "project_root": project_root,
        "source_revision": revision,
        # 工作树脏说明当时的**内容**未必等于 HEAD ⇒ 记录必须可见
        "source_clean": source_clean,
        "declaration": {
            "fingerprint": fingerprint,
            "skill_files": declared_facts["skill_files"],
            "hooks": [[row["event"], row["matcher"], row["command"]]
                      for row in declared_facts["hooks"]],
        },
        "observed_at": now(),
        "command": command or [],
        "exit_code": exit_code,
        "log": {"path": os.path.abspath(log_path), "sha256": log_sha,
                "bytes": os.path.getsize(log_path)},
        **verdicts,
        "boundary": ("只覆盖技能数量与 Hook 执行；指令是否进上下文仍 UNRESOLVED。"
                     "记录绑定源码版本 + 声明面指纹；工作树脏时最高只到 PARTIAL。"
                     "取证的是**这一次会话**，不是「以后都这样」。"),
    }
    directory = os.path.join(persistence.store_root(store_root), "environment", "runtime")
    persistence.atomic_write_json(os.path.join(directory, f"{payload['attestation_id']}.json"),
                                  payload)
    persistence.atomic_write_json(os.path.join(directory, "latest.json"),
                                  {"attestation_id": payload["attestation_id"],
                                   "source_revision": revision, "observed_at": now()})
    payload["path"] = os.path.join(directory, f"{payload['attestation_id']}.json")
    return payload


def current(project_root: str, store_root: str = "") -> dict:
    """当前版本上**仍然有效**的取证；没有/过期都如实说，⛔ 不塌成绿。"""
    directory = os.path.join(persistence.store_root(store_root), "environment", "runtime")
    pointer = os.path.join(directory, "latest.json")
    if not os.path.isfile(pointer):
        return {"status": "UNKNOWN",
                "reason": "还没有任何运行时取证记录。",
                "how": "在项目根跑一次 `agentos environment attest --run`（会启动一次真实客户端会话）。"}
    try:
        latest = persistence.read_json(pointer)
        payload = persistence.read_json(os.path.join(directory,
                                                     f"{latest['attestation_id']}.json"))
    except Exception as exc:                                  # noqa: BLE001 - 记录损坏要现形
        return {"status": "UNKNOWN", "reason": f"取证记录不可读：{type(exc).__name__}"}
    current_revision = workspace.revision(os.path.abspath(project_root))
    if payload.get("source_revision") != current_revision:
        return {"status": "STALE", "attestation_id": payload.get("attestation_id"),
                "observed_at": payload.get("observed_at"),
                "attested_revision": payload.get("source_revision"),
                "current_revision": current_revision,
                "reason": "取证发生在别的源码版本上 ⇒ 对当前版本不成立，需要重新取证。"}
    recorded = payload.get("declaration") or {}
    recorded_fingerprint = recorded.get("fingerprint")
    if not recorded_fingerprint:
        return {"status": "STALE", "attestation_id": payload.get("attestation_id"),
                "observed_at": payload.get("observed_at"),
                "reason": ("该取证记录没有声明面指纹（旧格式）⇒ 无法证明与当前盘上声明一致，"
                           "需要重新取证。")}
    declared_facts = declared(os.path.abspath(project_root))
    current_fingerprint = declaration_fingerprint(declared_facts)
    if current_fingerprint != recorded_fingerprint:
        # HEAD 不变但盘上新增/改动了 Skill / Hook（例如未提交的新 Skill）也走这里。
        return {"status": "STALE", "attestation_id": payload.get("attestation_id"),
                "observed_at": payload.get("observed_at"),
                "attested_revision": payload.get("source_revision"),
                "recorded_declaration_fingerprint": recorded_fingerprint,
                "current_declaration_fingerprint": current_fingerprint,
                "recorded_skills": len(recorded.get("skill_files") or []),
                "current_skills": len(declared_facts["skill_files"]),
                "reason": ("盘上声明面（skills 的路径/内容与 hooks 的 event/matcher/command）"
                           "在取证后变化 ⇒ 取证对当前声明不成立，需要重新取证。")}
    status = payload.get("status")
    reason = payload.get("status_reason")
    if status == ATTESTED and payload.get("source_clean") is not True:
        # 旧记录 / 手改记录的兜底：没有「脏树可见」证据时 ⛔ 不得继续读成 ATTESTED。
        status = PARTIAL
        reason = reason or "取证记录未证明 source_clean=True ⇒ 不能判成 ATTESTED。"
    return {"status": status,
            "attestation_id": payload.get("attestation_id"),
            "observed_at": payload.get("observed_at"),
            "source_revision": payload.get("source_revision"),
            "source_clean": payload.get("source_clean", None),
            "declaration_fingerprint": recorded_fingerprint,
            "status_reason": reason,
            "skills": payload.get("skills"), "hooks": payload.get("hooks"),
            "instructions": payload.get("instructions"),
            "log": payload.get("log")}


def run_client(project_root: str, store_root: str, *, client: str = "claude",
               prompt: str = "OK", timeout: int = 180) -> dict:
    """跑一次真实客户端会话取日志。⚠️ 会消耗一次极小的模型调用与真实 Hook 副作用。"""
    project_root = os.path.abspath(project_root)
    directory = os.path.join(persistence.store_root(store_root), "logs", "runtime-attest")
    os.makedirs(directory, exist_ok=True)
    stamp = now().replace(":", "").replace("-", "")
    log_path = os.path.join(directory, f"{stamp}.log")
    command = [client, "-p", prompt, "--output-format", "text", "--debug-file", log_path]
    try:
        finished = subprocess.run(command, cwd=project_root, capture_output=True,
                                  text=True, timeout=timeout, check=False)
    except FileNotFoundError:
        return {"status": "CLIENT_MISSING",
                "reason": f"找不到客户端可执行文件 {client!r} ⇒ ⛔ 没有读数，不是「未加载」。",
                "command": command}
    except subprocess.TimeoutExpired:
        return {"status": "TIMEOUT",
                "reason": f"客户端在 {timeout}s 内没有结束 ⇒ 没有可用日志，⛔ 不推断。",
                "command": command, "log": {"path": log_path}}
    if not os.path.isfile(log_path):
        return {"status": "NO_LOG", "reason": "客户端没有写出 debug 日志 ⇒ ⛔ 不推断加载状态。",
                "command": command, "exit_code": finished.returncode}
    return record(project_root, store_root, log_path, exit_code=finished.returncode,
                  command=command)


def render_note(verdict: dict) -> str:
    """给其它模块的一句话边界说明（⛔ 不要它们各自解释一遍）。"""
    status = verdict.get("status")
    if status in (ATTESTED, PARTIAL, FAILED):
        return (f"运行时取证 {verdict.get('attestation_id')}（{verdict.get('observed_at')}）："
                f"{status}；指令加载仍 UNRESOLVED。")
    return f"运行时取证 {status}：{verdict.get('reason', '')}"


def load_record(path: str) -> dict:
    with open(os.path.abspath(path), encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise ValueError(f"不是运行时取证记录：{path}")
    return data
