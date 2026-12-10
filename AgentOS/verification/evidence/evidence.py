"""证据登记：**记录一条可复跑的读数**。

⭐ 四条硬要求：① 带命令与读数，⛔ 不接受「已修复 / 已通过」这种自报；
② 写错的读数可以 `amend` 改口，但旧读数**逐字保留**在 `superseded`（划去不删）；
③ 同 id ⛔ 不得覆盖；
④ 只有显式声明输入文件的证据才绑定输入内容——「测过了」必须能回答**测的输入没有被改写**。普通证据不采集通用 Git 版本。

⚠️ 本模块不判断证据强弱——那是验收方（`verification/acceptance/`）与人类的事。
"""
from __future__ import annotations

import re

from AgentOS.core.errors import AgentOSError
from AgentOS.core.identity import now, require_text
from AgentOS.reality import workspace

KINDS = ("test", "reading", "file", "review")
OUTCOMES = ("PASS", "FAIL", "UNKNOWN")
#: 纯自报（README 四条硬要求的①）：⛔「已修复 / 已通过」不是读数。
_SELF_REPORT = {"已通过", "已修复", "通过", "完成", "修复完成", "ok", "okay", "done",
                "passed", "success", "lgtm", "✅"}
#: 可复跑命令的形状（test/reading 必须有）：路径、脚本、CLI 名或 `调用方.函数`。
_COMMAND_HINTS = ("/", "\\", "::", "pytest", "agentos", "venv", "python", ".py", ".sh",
                  ".json", "coop", "coop.py", "workflow", "run(")

#: 「通过」读数的形状；`outcome=PASS` 必须能在 ref 里找到它（⛔ 自报不算）。
_PASSING = re.compile(r"\b\d+\s+passed\b|\bexit\s*0\b|\brc\s*=\s*0\b|\bgaps\s*=\s*\[\]"
                      r"|ALL_VERIFIED|ALL_CASES_HONOURED|\bok\b|全过|自测通过", re.I)
_FAILING = re.compile(r"\b\d+\s+failed\b|\bexit\s+[1-9]\d*\b|\brc\s*=\s*[1-9]\d*\b|\bfailed\b",
                      re.I)
_NEGATED_PASS = re.compile(r"\bnot\s+(?:ok|okay|passed|passing|verified|successful)\b"
                           r"|\b(?:verification|validation|test)\s+did\s+not\s+pass\b"
                           r"|未通过|不通过|验证失败", re.I)


def _require_reading(kind: str, ref: str) -> str:
    """`test`/`reading` 的 ref 必须是「命令 + 读数」，⛔ 不接受一句自报。"""
    text = " ".join(ref.split())
    if kind in ("test", "reading"):
        if text.strip(" 。.!；;、").lower() in _SELF_REPORT:
            raise AgentOSError(
                f"证据是纯自报（{ref!r}）：⛔「已通过/已修复」不是读数，"
                "请写命令 + 实际输出（如 `venv/bin/python -m pytest … → 12 passed`）")
        if not any(hint in text for hint in _COMMAND_HINTS):
            raise AgentOSError(
                f"证据缺少可复跑命令（{ref!r}）：⛔ 至少写出命令或脚本路径 + 读数")
    return ref


def derive_outcome(ref: str) -> str:
    """从 ref 里**现读**结果：最后一个读数信号说了算，⛔ 不按关键字出现顺序猜。

    覆盖判据只有一条：`PASS` 才算覆盖。`UNKNOWN`（没写读数）与 `FAIL` 都不算——
    实测「`pytest -q → 3 failed` + `--accepts AC-1`」曾让 finalize 直接判 DONE。
    """
    text = " ".join((ref or "").split())
    if _NEGATED_PASS.search(text):
        return "FAIL"
    hits = [(m.start(), "PASS") for m in _PASSING.finditer(text)]
    hits += [(m.start(), "FAIL") for m in _FAILING.finditer(text)]
    if not hits:
        return "UNKNOWN"
    return max(hits)[1]


def outcome_of(row: dict) -> str:
    """显式拒绝/未知保留；显式PASS必须与实际ref读数一致，不能洗白失败。"""
    explicit = row.get("outcome")
    ref = str(row.get("ref") or "")
    if explicit == "PASS":
        try:
            _require_reading(str(row.get("kind") or ""), ref)
            return _check_outcome(str(row.get("kind") or ""), ref, row.get("accepts") or (), "PASS")
        except AgentOSError:
            return "FAIL" if _FAILING.search(ref) or _NEGATED_PASS.search(ref) else "UNKNOWN"
    return explicit if explicit in OUTCOMES else derive_outcome(ref)


def _check_outcome(kind: str, ref: str, accepts, outcome: str) -> str:
    """覆盖验收项的证据必须显式声明结果：`PASS` 要能在 ref 里找到通过读数。

    ⛔ 为什么不能只按 id 记覆盖：覆盖 = 「有一个 id 指向 AC」与「那条读数是通过」无关，
    实测 `--ref "pytest -q → 3 failed" --accepts AC-1` 曾让 finalize 直接判 DONE。
    """
    if outcome not in OUTCOMES:
        raise AgentOSError(f"证据结果 {outcome!r} 不在闭集 {OUTCOMES}")
    if accepts and outcome == "FAIL":
        raise AgentOSError(
            "失败的读数 ⛔ 不得声明覆盖验收项：先修好并给出通过读数，或保留 accepts 为空")
    if outcome == "PASS":
        text = " ".join(ref.split())
        if _NEGATED_PASS.search(text):
            raise AgentOSError(f"ref含明确否定读数，不能标PASS：{ref!r}")
        if _SELF_REPORT and text.strip(" 。.!；;、").lower() in _SELF_REPORT:
            raise AgentOSError(f"纯自报不得标 PASS：{ref!r}")
        if not _PASSING.search(text):
            raise AgentOSError(
                f"标 PASS 但 ref 里没有通过读数（{ref!r}）：请写实际输出"
                "（`N passed` / `rc=0` / `gaps=[]` / `ALL_VERIFIED`）")
        if _FAILING.search(text) and not re.search(r"\bfailed before\b|修复前|负控", text):
            raise AgentOSError(f"ref 同时含失败读数，⛔ 不得标 PASS：{ref!r}")
    return outcome


def _binding(repo_root: str, source_paths=()) -> dict:
    """普通证据不采集版本；显式输入闭包保留版本留痕并做内容绑定。"""
    if not source_paths:
        return {}
    result = {"source_revision": workspace.revision(repo_root),
              "source_clean": workspace.is_clean(repo_root)}
    try:
        result["source_binding"] = workspace.content_binding(repo_root, source_paths)
    except (OSError, ValueError, TypeError) as exc:
        raise AgentOSError(f"证据输入绑定失败：{exc}") from exc
    return result


def validate_accepts(mission, accepts=()) -> list[str]:
    accepted = [str(a).strip() for a in accepts if str(a).strip()]
    known = {item["id"] for item in mission.data.get("acceptance") or ()}
    unknown = sorted(set(accepted) - known)
    if unknown:
        raise AgentOSError(f"证据覆盖了不存在的验收项：{unknown}（现有 {sorted(known)}）"
                           "——⛔ 拼错的 id 不得静默登记成「已覆盖」")
    return accepted


def add(mission, *, evidence_id: str, kind: str, ref: str, accepts=(), repo_root: str,
        outcome: str = "", source_paths=()) -> dict:
    # 终态只复核：新事实走新 Mission（⛔ 事后补证据会把 DONE-with-gaps 洗成绿）。
    mission.require_mutable()
    evidence_id = require_text(evidence_id, "--id")
    if any(row["id"] == evidence_id for row in mission.evidence):
        raise AgentOSError(f"证据 id {evidence_id} 已存在（⛔ 同 id 不同内容不得覆盖；写错了用 amend）")
    if kind not in KINDS:
        raise AgentOSError(f"证据种类 {kind!r} 不在闭集 {KINDS}")
    accepted = validate_accepts(mission, accepts)
    if accepted and not outcome:
        raise AgentOSError(
            "覆盖验收项的证据必须声明结果 --outcome PASS/FAIL/UNKNOWN："
            "⛔「有 id 指向 AC」不等于「那条读数是通的」")
    text = _require_reading(kind, require_text(ref, "--ref"))
    row = {"id": evidence_id, "kind": kind, "ref": text,
           "accepts": accepted, "at": now(), **_binding(repo_root, source_paths)}
    if outcome:
        row["outcome"] = _check_outcome(kind, text, accepted, outcome)
    mission.evidence.append(row)
    mission.log(f"evidence {evidence_id} added")
    return row


def amend(mission, *, evidence_id: str, ref: str, repo_root: str,
          outcome: str = "", source_paths=None) -> dict:
    """改口 = 重新测量：必须给**新的**读数，⛔ 同一句重写只改版本等于伪造重测。"""
    mission.require_mutable()
    row = next((e for e in mission.evidence if e["id"] == evidence_id), None)
    if row is None:
        raise AgentOSError(f"证据 {evidence_id!r} 未登记 ⇒ 先 evidence add")
    if outcome and outcome not in OUTCOMES:
        raise AgentOSError(f"证据结果 {outcome!r} 不在闭集 {OUTCOMES}")
    new_ref = _require_reading(str(row.get("kind") or ""), require_text(ref, "--ref"))
    if " ".join(new_ref.split()) == " ".join(str(row.get("ref") or "").split()):
        raise AgentOSError(
            "amend 必须给出新的读数：⛔ 原样重写同一句只改绑定信息不是重新测量")
    accepted = row.get("accepts") or ()
    if accepted and not (outcome or row.get("outcome")):
        raise AgentOSError("改口覆盖验收项的证据必须重新声明 --outcome PASS/FAIL/UNKNOWN")
    effective_outcome = outcome or row.get("outcome", "")
    if effective_outcome:
        effective_outcome = _check_outcome(
            str(row.get("kind") or ""), new_ref, accepted, effective_outcome)
    # 所有可能失败的测量先完成；拒绝改口不得污染原记录或历史。
    if source_paths is None:
        source_paths = tuple(item["path"] for item in row.get("source_binding", {}).get("files", ()))
    elif not source_paths and "source_binding" in row:
        raise AgentOSError("改口不得静默撤销已有输入闭包绑定")
    binding = _binding(repo_root, source_paths)
    amended_at = now()
    previous = {"ref": row["ref"], "at": row.get("at", ""),
                "replaced_at": amended_at}
    if "source_revision" in row:
        previous["source_revision"] = row["source_revision"]
    if "outcome" in row:
        previous["outcome"] = row["outcome"]
    if "source_binding" in row:
        previous["source_binding"] = row["source_binding"]
    row.setdefault("superseded", []).append(previous)
    row["ref"] = new_ref
    if effective_outcome:
        row["outcome"] = effective_outcome
    row["at"] = amended_at
    row.update(binding)          # 改口 = 重新测量 ⇒ 重新绑定显式输入（如有）
    mission.log(f"evidence {evidence_id} amended")
    return row
