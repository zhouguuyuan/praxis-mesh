"""方案比选（Alternatives）系统。

实现参考内容 §3.4 alternatives：
在做出技术决策前，对多个不同方案进行显式权衡与优劣比选（Pros/Cons/Trade-offs），
杜绝单一思维或把未经比较的第一种想法当成唯一选择。
"""
from __future__ import annotations

import fcntl
import os
import re

from AgentOS.core import identity, persistence
from AgentOS.core.errors import AgentOSError

SCHEMA = "agentos.alternative/1"
_ID = re.compile(r"^AGOS-ALT-[0-9]{4}$")


def _directory(root: str) -> str:
    path = os.path.join(persistence.store_root(root), "deliberation", "alternatives")
    os.makedirs(path, exist_ok=True)
    return path


def _path(root: str, comparison_id: str) -> str:
    if not isinstance(comparison_id, str) or not _ID.fullmatch(comparison_id):
        raise AgentOSError(f"方案比选 id 形如 AGOS-ALT-0001，收到 {comparison_id!r}")
    return os.path.join(_directory(root), f"{comparison_id}.json")


def _lock(directory: str):
    handle = open(os.path.join(directory, ".lock"), "a+b")
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    return handle


def create_comparison(*, problem: str, options: list[dict],
                      single_option_reason: str = "",
                      proposal_id: str = "",
                      by: str = "", root: str = "") -> dict:
    """创建方案比选。必须比较 ≥2 个方案，或者提供充分的 single_option_reason。"""
    problem = identity.require_text(problem, "problem")
    opts = list(options or [])
    if len(opts) < 2 and not single_option_reason.strip():
        raise AgentOSError("方案比选必须包含 ≥2 个方案，或者写明 single_option_reason（为什么只有一条路）")

    normalized_opts = []
    for opt in opts:
        name = identity.require_text(opt.get("name"), "option.name")
        desc = identity.require_text(opt.get("description"), "option.description")
        pros = [str(p).strip() for p in opt.get("pros", []) if str(p).strip()]
        cons = [str(c).strip() for c in opt.get("cons", []) if str(c).strip()]
        trade_offs = str(opt.get("trade_offs", "")).strip()
        normalized_opts.append({
            "name": name,
            "description": desc,
            "pros": pros,
            "cons": cons,
            "trade_offs": trade_offs
        })

    directory = _directory(root)
    with _lock(directory):
        serials = [int(name[-9:-5]) for name in os.listdir(directory)
                   if re.fullmatch(r"AGOS-ALT-[0-9]{4}\.json", name)]
        serial = max([persistence.id_highwater(directory), *serials]) + 1
        if serial > 9999:
            raise AgentOSError("AGOS-ALT 编号已用尽")
        persistence.set_id_highwater(directory, serial)
        alt_id = identity.make_id("ALT", serial)

        row = {
            "schema": SCHEMA,
            "alternative_id": alt_id,
            "proposal_id": proposal_id,
            "problem": problem,
            "single_option_reason": single_option_reason.strip(),
            "options": normalized_opts,
            "selected_option": "",
            "selection_reason": "",
            "created_by": by,
            "created_at": identity.now(),
            "status": "OPEN"
        }
        persistence.atomic_write_json(_path(root, alt_id), row)
        return row


def select_option(comparison_id: str, *, selected_option: str, reason: str,
                  root: str = "") -> dict:
    """选择最终方案并记录选择理由。"""
    selected_option = identity.require_text(selected_option, "selected_option")
    reason = identity.require_text(reason, "selection_reason")

    path = _path(root, comparison_id)
    if not os.path.exists(path):
        raise AgentOSError(f"方案比选记录不存在: {comparison_id}")

    record = persistence.read_json(path)
    # 检查选项是否存在
    option_names = [opt["name"] for opt in record["options"]]
    if selected_option not in option_names and not record.get("single_option_reason"):
        raise AgentOSError(f"选中的方案 {selected_option!r} 不在候选列表 {option_names} 中")

    record["selected_option"] = selected_option
    record["selection_reason"] = reason
    record["status"] = "DECIDED"
    record["decided_at"] = identity.now()
    persistence.atomic_write_json(path, record)
    return record


def get_comparison(comparison_id: str, *, root: str = "") -> dict:
    return persistence.read_json(_path(root, comparison_id))


def list_comparisons(*, status: str = "", root: str = "") -> list[dict]:
    directory = _directory(root)
    if not os.path.exists(directory):
        return []
    records = []
    for name in sorted(os.listdir(directory)):
        if re.fullmatch(r"AGOS-ALT-[0-9]{4}\.json", name):
            rec = persistence.read_json(os.path.join(directory, name))
            if not status or rec.get("status") == status:
                records.append(rec)
    return records
