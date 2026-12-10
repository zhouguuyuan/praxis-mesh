"""加载校验：**配置能不能被客户端读懂**——静态事实，⛔ 不等于已生效。

⭐ 用户设计 §7（DEE）边界：`environment/validation/` 验证开发环境本身；
`verification/` 验证工程任务交付。所以这里只回答：
- 部署产物的 frontmatter 是否合法、必填字段在不在；
- `settings.json` 是否合法 JSON、Hook 脚本是否存在、Hook 是否转调统一校验器
  （HIGH finding 使静态校验失败，与 `environment hooks` 同一读数）；
- 运行时是否真的加载：**恒为 UNKNOWN**（要真实会话取证，⛔ 不得手改成绿）。
"""
from __future__ import annotations

import json
import os

from AgentOS.environment import frontmatter
from AgentOS.environment.deployment import installer
from AgentOS.environment.hooks import hook_registry
from AgentOS.environment.validation import runtime_attestation

SCHEMA = "agentos.environment-load-validation/1"


def _skill_check(path: str) -> list[str]:
    fields, body, problem = frontmatter.parse_file(path)
    problems = [problem] if problem else []
    for key in ("name", "description"):
        if not str(fields.get(key) or "").strip():
            problems.append(f"缺 frontmatter 字段 {key}")
    if not body.strip():
        problems.append("正文为空")
    return problems


def _rule_check(path: str) -> list[str]:
    fields, _body, problem = frontmatter.parse_file(path)
    problems = [problem] if problem else []
    paths = fields.get("paths")
    if not isinstance(paths, list) or not paths:
        problems.append("缺 paths 作用域")
    return problems


def _high_hook_findings(project_root: str) -> list[dict]:
    """HIGH finding = 这条防线不会触发 / 没转调统一校验器（`environment hooks` 也据此判失败）。"""
    return [row for row in hook_registry.scan(project_root)["findings"]
            if row.get("severity") == "HIGH"]


def _finding_text(row: dict) -> str:
    return f"{row.get('kind')}: {row.get('detail') or ''}".strip()


def validate(project_root: str, store_root: str = "") -> dict:
    project_root = os.path.abspath(project_root)
    record = installer.last_deployment(store_root)
    results = []
    high_hook_findings = _high_hook_findings(project_root)
    if not record or record.get("status") != "DEPLOYED":
        return {"schema": SCHEMA, "status": "NOT_DEPLOYED",
                "checks": [], "hook_findings": high_hook_findings,
                "runtime_validation": runtime_attestation.current(project_root,
                                                                  store_root),
                "reason": "尚无有效部署记录 ⇒ 只能校验当前存在的配置（走 environment plan）"}
    for row in record.get("deployed") or ():
        path = os.path.join(project_root, row["path"])
        problems: list[str] = []
        if not os.path.isfile(path):
            problems = ["文件缺失"]
        elif row.get("kind") == "skill":
            problems = _skill_check(path)
        elif row.get("kind") == "rule":
            problems = _rule_check(path)
        elif row.get("kind") == "agent":
            fields, _body, problem = frontmatter.parse_file(path)
            problems = ([problem] if problem else []) + [
                f"缺 frontmatter 字段 {key}" for key in ("name", "description")
                if not str(fields.get(key) or "").strip()]
        results.append({"path": row["path"], "kind": row.get("kind"),
                        "status": "VALID" if not problems else "INVALID",
                        "problems": problems})
    settings_problem = settings_json_problem(project_root)
    if settings_problem:
        results.append({"path": ".claude/settings.json", "kind": "settings",
                        "status": "INVALID", "problems": [settings_problem]})
    if high_hook_findings:
        # ⭐ HIGH finding 是「这条防线不会触发/没有转调统一校验器」——与 `environment hooks`
        # （rc=1 when counts.high）同一属性 ⇒ ⛔ 不能只写进输出字段而让 status 继续 VALID。
        results.append({"path": ".claude/settings.json", "kind": "hooks",
                        "status": "INVALID",
                        "problems": [_finding_text(row) for row in high_hook_findings]})
    invalid = [row for row in results if row["status"] != "VALID"]
    status = ("STATIC_INVALID" if invalid else
              "STATIC_VALID_RUNTIME_UNKNOWN")
    return {"schema": SCHEMA, "build_id": record.get("build_id"),
            "status": status, "checks": results,
            "hook_findings": high_hook_findings,
            "runtime_validation": runtime_attestation.current(project_root, store_root),
            "merge_required": record.get("merge_required") or [],
            "boundary": ("静态通过 ≠ 客户端已加载。HIGH 级 Hook finding 会使 status 变 "
                         "STATIC_INVALID（与 `environment hooks` 同源）。runtime_validation "
                         "只取自 `environment attest` 的真实会话取证；没有取证时如实报 UNKNOWN。")}


def settings_json_problem(project_root: str) -> str:
    path = os.path.join(os.path.abspath(project_root), ".claude", "settings.json")
    if not os.path.isfile(path):
        return ""
    try:
        with open(path, encoding="utf-8") as handle:
            json.load(handle)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return f".claude/settings.json 不可解析：{type(exc).__name__}"
    return ""
