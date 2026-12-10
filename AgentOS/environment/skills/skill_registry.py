"""Skill 生命周期（PSEP）：**先有 Spec，再谈生成；准入要算成本**。

⭐ 用户设计 §5（PSEP）：Skill 的生成不应完全靠 LLM 自由发挥。本模块负责：
- 静态准入：必备字段、正/负夹具是否声明、依赖路径是否存在、上下文成本；
- 失效判定：依赖变化 ⇒ `REVALIDATION_REQUIRED`（⛔ 不因哈希变化直接判失效）；
- 部署观测：客户端里是否真有对应 `SKILL.md`（⛔ 存在 ≠ 已加载 ≠ 有效）。

⛔ 本模块不执行夹具（那是 `skill_evaluator`），也不改部署产物（那是 compiler/deployer）。
"""
from __future__ import annotations

import os
import subprocess

from AgentOS.environment import config
from AgentOS.environment.profiling import capability_inventory
from AgentOS.reality import workspace

SCHEMA = "agentos.skill-registry/1"
REQUIRED_FIELDS = ("skill_id", "name", "purpose", "procedure", "triggers", "requires")


def specs() -> list[dict]:
    return list(config.capabilities().get("skills") or ())


def _fixture_problems(item: dict) -> list[str]:
    fixtures = item.get("fixtures") or {}
    if not isinstance(fixtures, dict):
        return ["fixtures 必须是 {positive, negative} 映射"]
    problems = []
    for kind in ("positive", "negative"):
        row = fixtures.get(kind)
        if not isinstance(row, dict):
            problems.append(f"缺 {kind} 夹具（正负两类都要，否则无法证明它会为假）")
            continue
        if not str(row.get("command") or "").strip():
            problems.append(f"{kind} 夹具缺 command")
        expected = row.get("expect_exit_zero")
        if not isinstance(expected, bool):
            problems.append(f"{kind} 夹具必须显式写 expect_exit_zero")
        if kind == "negative" and expected is True:
            problems.append("negative 夹具不得期望 exit 0（那证明不了它会失败）")
    return problems


def static_findings(item: dict, project_root: str) -> list[str]:
    problems = [f"缺必填字段 {field}" for field in REQUIRED_FIELDS
                if not item.get(field)]
    if not isinstance(item.get("procedure"), list) or not item.get("procedure"):
        problems.append("procedure 必须是非空步骤列表")
    problems.extend(_fixture_problems(item))
    for dependency in item.get("depends_on") or ():
        if not os.path.exists(os.path.join(project_root, str(dependency))):
            problems.append(f"depends_on 路径不存在：{dependency}")
    return problems


def context_cost(item: dict) -> int:
    """上下文成本代理：purpose + procedure 的字节数（⛔ 不是 token 实测）。"""
    text = str(item.get("purpose") or "") + "\n" + "\n".join(item.get("procedure") or ())
    return len(text.encode("utf-8"))


def evaluate(project_root: str, store_root: str = "") -> dict:
    """对每个 Spec 出静态判词 + 部署观测 + 失效状态；`[]` findings = 全部可准入。"""
    project_root = os.path.abspath(project_root)
    inventory = capability_inventory.build(project_root, store_root)
    states = {row["name"]: row for row in inventory["capabilities"]}
    rows = []
    for item in specs():
        name = str(item.get("name"))
        problems = static_findings(item, project_root)
        state = states.get(name, {})
        rows.append({
            "skill_id": item.get("skill_id"), "name": name,
            "admission": "ADMITTED" if not problems else "REJECTED",
            "problems": problems,
            "context_cost_bytes": context_cost(item),
            "deployment": state.get("state", "UNKNOWN"),
            "deployed_path": state.get("deployed_path", ""),
            "stale": staleness(item, project_root, store_root),
        })
    admitted = sum(1 for row in rows if row["admission"] == "ADMITTED")
    return {"schema": SCHEMA, "project_root": project_root, "skills": rows,
            "counts": {"skills": len(rows), "admitted": admitted,
                       "rejected": len(rows) - admitted},
            "boundary": ("静态准入不证明行为有效；"
                         "⛔ ADMITTED ≠ VERIFIED（后者要 behavior_evaluator 在当前版本 PASS）。")}


def staleness(item: dict, project_root: str, store_root: str = "") -> dict:
    """依赖变化 ⇒ `REVALIDATION_REQUIRED`；从未验证 ⇒ `NEVER_VALIDATED`。

    ⚠️ 版本唯一来源 = `environment/validation/<name>.json` 里的 `source_revision`（评估时机器写的）。
    原实现在 canonical 里读手填的 `validated_against`：那个字段**没有生产者**，只会变成
    「人往 YAML 里抄一个值」，抄错也没人发现 ⇒ 2026-10-27 移除（§6：没有生产者的字段是缺陷）。
    """
    record = capability_inventory._validation(     # 读法是它那一份，⛔ 不在这里复制第二份
        os.path.abspath(store_root) if store_root else "", str(item.get("name") or ""))
    dependencies = [str(path) for path in item.get("depends_on") or ()]
    if not record:
        return {"state": "NEVER_VALIDATED", "reason": "还没有行为评估记录"}
    revision = str(record.get("source_revision") or "")
    if not revision or revision == workspace.UNVERSIONED:
        return {"state": "UNKNOWN", "reason": "评估记录没有绑定源码版本"}
    if record.get("source_clean") is False:
        return {"state": "REVALIDATION_REQUIRED",
                "reason": "评估是在脏工作区上做的 ⇒ 对应不到任何提交，证据不可复现"}
    try:
        output = subprocess.run(
            ["git", "-C", os.path.abspath(project_root), "diff", "--name-only",
             revision, "HEAD", "--", *dependencies],
            capture_output=True, text=True, check=False, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"state": "UNKNOWN", "reason": f"{type(exc).__name__}: {exc}"}
    if output.returncode != 0:
        return {"state": "UNKNOWN",
                "reason": f"git diff 失败：{(output.stderr or '').strip()[:120]}"}
    changed = [line for line in output.stdout.splitlines() if line.strip()]
    if changed:
        return {"state": "REVALIDATION_REQUIRED", "changed": changed,
                "reason": "依赖文件在验证之后有提交 ⇒ 需要重新做行为评估（⛔ 不是自动失效）"}
    if revision != workspace.revision(project_root):
        return {"state": "REVALIDATION_REQUIRED",
                "reason": "验证版本不是当前 HEAD，且依赖无差异"}
    if not workspace.is_clean(project_root):
        return {"state": "REVALIDATION_REQUIRED",
                "reason": "工作区有未提交改动 ⇒ 无法确认现在这版就是被评估的那版"}
    return {"state": "CURRENT", "reason": ""}
