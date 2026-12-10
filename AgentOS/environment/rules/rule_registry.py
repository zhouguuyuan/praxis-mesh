"""Rules 生命周期：**声明的路径范围必须真的匹配到文件**。

⭐ 用户设计 §3.2：Rules 是「按路径加载的持续约束」。两个实际失效方式：
1. `paths:` 写得对，但目录早已改名 ⇒ 规则**从不生效**（`DEAD_SCOPE`）；
2. 两条规则覆盖同一批文件 ⇒ 迟早给出互相冲突的要求（`OVERLAP`，advisory）。

⛔ 本模块不判断规则内容对不对，也不修改规则；只回答「它现在会作用到哪里」。
"""
from __future__ import annotations

import fnmatch
import os
from collections import defaultdict

from AgentOS.environment import frontmatter
from AgentOS.reality import snapshots

SCHEMA = "agentos.rule-registry/1"


def _rule_files(project_root: str) -> list[str]:
    return [path for path in snapshots.instruction_paths(project_root)
            if path.startswith(".claude/rules/") and path.endswith(".md")]


def _repo_files(project_root: str) -> list[str]:
    """规则作用面的分母：复用 git 适配层的文件清单（⛔ 不在此重写 `git ls-files`）。"""
    from AgentOS.integrations.git import adapter as git_adapter

    return git_adapter.list_files(project_root)


def _matches(patterns, files: list[str]) -> list[str]:
    hits = set()
    for pattern in patterns:
        for path in files:
            if fnmatch.fnmatch(path, pattern):
                hits.add(path)
    return sorted(hits)


def scan(project_root: str) -> dict:
    project_root = os.path.abspath(project_root)
    files = _repo_files(project_root)
    rules = []
    coverage: dict[str, list[str]] = defaultdict(list)
    findings = []
    for relative in _rule_files(project_root):
        full = os.path.join(project_root, relative)
        fields, body, problem = frontmatter.parse_file(full)
        paths = fields.get("paths") if isinstance(fields.get("paths"), list) else (
            [fields["paths"]] if fields.get("paths") else [])
        matched = _matches(paths, files)
        status = "OK"
        if problem:
            status = "INVALID_FRONTMATTER"
            findings.append({"kind": "rule-frontmatter-invalid", "rule": relative,
                             "detail": problem})
        elif not paths:
            status = "NO_SCOPE"
            findings.append({"kind": "rule-without-scope", "rule": relative,
                             "detail": "没有 paths ⇒ 无法按路径加载，只能当全局规则"})
        elif not matched:
            status = "DEAD_SCOPE"
            findings.append({"kind": "rule-dead-scope", "rule": relative,
                             "paths": paths,
                             "detail": "声明的 paths 在当前工作区匹配不到任何文件"})
        for path in matched:
            coverage[path].append(relative)
        rules.append({"rule": relative, "paths": paths, "bytes": os.path.getsize(full),
                      "matched_files": len(matched), "status": status,
                      "body_chars": len(body)})
    for path, owners in sorted(coverage.items()):
        if len(owners) > 1:
            findings.append({"kind": "rule-scope-overlap", "path": path,
                             "rules": sorted(owners), "severity": "advisory",
                             "detail": f"{path} 同时被 {len(owners)} 条规则覆盖"})
    return {"schema": SCHEMA, "project_root": project_root,
            "rules": rules, "findings": findings,
            "counts": {"rules": len(rules), "matched_files": len(coverage),
                       "files_in_scope": len(files)},
            "boundary": "路径规则不是访问控制；⛔ 它只说明约束的适用面。"}
