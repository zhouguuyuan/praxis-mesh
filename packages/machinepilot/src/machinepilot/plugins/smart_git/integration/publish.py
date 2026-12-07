"""远端默认分支的维护连接；Baton 保持 issue/PR/合并的唯一任务所有者。"""
from __future__ import annotations

import json
from pathlib import Path
import re
import time
from urllib.parse import quote


def gh_json(host, *args):
    return json.loads(host.command(["gh", *args], timeout=90).stdout)


def remote_info(policy, host):
    slug = policy.get("github") or ""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*", slug) or slug.lower() != policy["id"].lower():
        raise ValueError("维护目标必须是明确匹配的 canonical GitHub 仓库")
    if not policy.get("allowed_paths") or not policy.get("validation", {}).get("commands"):
        raise ValueError("维护模式缺少冻结的允许路径或验证 argv")
    info = gh_json(host, "repo", "view", slug, "--json", "nameWithOwner,defaultBranchRef,viewerPermission,isArchived")
    if info.get("isArchived") or info.get("viewerPermission") not in ("WRITE", "MAINTAIN", "ADMIN"):
        raise ValueError("当前 GitHub 身份没有此目标的有效发布权限")
    if info["nameWithOwner"].lower() != slug.lower() or info["defaultBranchRef"]["name"] != policy["base_branch"]:
        raise ValueError("远端仓库或默认分支与冻结策略不一致")
    actor = gh_json(host, "api", "user")["login"]
    info["publisher"] = actor
    return info


def prepare_clone(policy, invocation, host, info):
    """只从远端获取 canonical 分支；绝不调用 review 的 snapshot()。"""
    clone = invocation.dirs.clone.resolve()
    expected_root = (host.STATE / "publish/clones").resolve()
    if not clone.is_relative_to(expected_root):
        raise ValueError("发布 clone 必须与本机 dirty 审查 clone 物理隔离")
    url = "https://github.com/" + info["nameWithOwner"] + ".git"
    clone.parent.mkdir(parents=True, exist_ok=True)
    if not clone.exists():
        host.command(["git", "init", "-q", str(clone)])
        host.git(clone, "remote", "add", "origin", url)
    if host.git(clone, "remote", "get-url", "origin").stdout.decode().strip() != url:
        raise ValueError("owned clone 的 remote 与 canonical 目标不同，保留不覆盖")
    # 认证仅由宿主 gh helper 提供；不写 token URL，不修改全局配置。
    host.git(clone, "config", "--replace-all", "credential.helper", "")
    host.git(clone, "config", "--add", "credential.helper", "!gh auth git-credential")
    for key in ("user.name", "user.email"):
        value = host.command(["git", "config", "--global", "--get", key]).stdout.decode().strip()
        if not value:
            raise ValueError("宿主缺少真实 git 提交身份")
        host.git(clone, "config", key, value)
    branch = policy["base_branch"]
    host.git(clone, "fetch", "--depth=50", "--no-tags", "origin",
             "+refs/heads/" + branch + ":refs/remotes/origin/" + branch, timeout=120)
    head = host.git(clone, "rev-parse", "refs/remotes/origin/" + branch).stdout.decode().strip()
    live = gh_json(host, "api", f"repos/{info['nameWithOwner']}/git/ref/heads/{quote(branch, safe='')}")
    if live.get("object", {}).get("sha") != head:
        raise RuntimeError("远端默认分支在准备期间变化，本轮不混用版本")
    host.git(clone, "checkout", "--detach", "--force", "refs/remotes/origin/" + branch)
    host.git(clone, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/" + branch)
    return head


def file_finding(policy, invocation, receipt, path, host, info):
    """只创建本工具的远端来源任务；创建结果未知时不盲目重试。"""
    from baton import pr
    issue = receipt.get("issue")
    if issue:
        return str(issue)
    marker = receipt.get("filing_intent")
    if marker:
        rows = gh_json(host, "api", f"repos/{info['nameWithOwner']}/issues?state=all&per_page=100")
        matches = [r for r in rows if "pull_request" not in r and marker in (r.get("body") or "")
                   and r.get("user", {}).get("login", "").lower() == info["publisher"].lower()]
        if len(matches) != 1:
            raise RuntimeError("创建 issue 的结果尚不能唯一确认；保留意图，不重复创建")
        receipt["issue"] = str(matches[0]["number"])
        host.write_json(path, receipt)
        return receipt["issue"]
    draft = receipt.get("draft")
    if receipt.get("source_kind") != "remote-default" or not draft or not receipt.get("head"):
        raise ValueError("只有已绑定远端默认分支 SHA 的 finding 可以进入维护")
    draft = Path(draft)
    if not draft.resolve().is_relative_to((invocation.dirs.state / "scan-drafts").resolve()):
        raise ValueError("finding 不属于当前仓库的 Baton draft 目录")
    title = Path(str(draft) + ".title").read_text().strip()
    text = Path(str(draft) + ".md").read_text()
    if not title or len(title) > 90 or not text or len(text.encode()) > 65536:
        raise ValueError("finding 标题或正文不合法")
    marker = f"<!-- local-maintenance source=remote-default base={receipt['head']} draft={draft.name} -->"
    receipt["filing_intent"] = marker
    host.write_json(path, receipt)  # 意图先于 GitHub 副作用，崩溃后先查真实结果。
    body = Path(str(draft) + ".body")
    host.write_text(body, text.rstrip() + "\n\n" + marker + "\n")
    created, labels = pr.create_issue(info["nameWithOwner"], title=title, body_file=str(body),
        labels=("ready-for-agent",), allow_unlabelled=False, context="remote default maintenance")
    if created.returncode != 0 or "ready-for-agent" not in labels:
        raise RuntimeError("维护 issue 创建结果未确认；不重发，等待远端核对")
    issue = created.stdout.strip().rsplit("/", 1)[-1]
    if not issue.isdecimal():
        raise RuntimeError("维护 issue URL 不合法；保留创建意图")
    receipt["issue"] = issue
    host.write_json(path, receipt)
    return issue


def deployment_results(policy, invocation, issue, host):
    from baton import pr, pr_contract
    history = pr.issue_history(policy["github"], issue) if issue else []
    results = []
    if history is None:
        results.append({"status": "unknown", "reason": "pr_history_unavailable"})
        history = []
    numbers = {str(item["number"]) for item in history}
    # 既有 Baton merge marker 是恢复入口；不另外维护部署任务队列。
    numbers.update(p.name.removeprefix("task-merged-pr-")
                   for p in invocation.dirs.state.glob("task-merged-pr-*")
                   if p.name.removeprefix("task-merged-pr-").isdigit())
    for number in sorted(numbers, key=int):
        data = pr.view(number, "state,mergeCommit,baseRefName,body,headRefName")
        if not data or data.get("state") != "MERGED" or data.get("baseRefName") != policy["base_branch"]:
            continue
        try:
            related, completion = pr_contract.relation(data)
        except ValueError:
            continue
        if not related or (issue and str(related) != str(issue) and not (invocation.dirs.state / f"task-merged-pr-{number}").exists()):
            continue
        sha = (data.get("mergeCommit") or {}).get("oid") or ""
        if not re.fullmatch(r"[0-9a-f]{40}", sha):
            results.append({"pr": number, "status": "unknown", "reason": "merge_sha_unavailable"})
            continue
        deploy = policy.get("deploy", {})
        if deploy.get("type") == "command" and deploy.get("approved") is True:
            live = gh_json(host, "api", f"repos/{policy['github']}/git/ref/heads/{quote(policy['base_branch'], safe='')}")
            if live.get("object", {}).get("sha") != sha:
                results.append({"pr": number, "merge_sha": sha, "status": "blocked", "reason": "merge_no_longer_default_head"})
                continue  # 旧 marker 不能在恢复时将较新的部署回滚到旧 merge。
        driver = host.module("local_deployment_driver", host.ROOT / "integration/deploy.py")
        outcome = driver.reconcile(policy["github"], sha, deploy, invocation.dirs.state)
        results.append({"pr": number, "merge_sha": sha, **outcome})
    return results


def run(policy, host, *, force=False, interval_hours=6):
    if policy.get("mode") != "maintain":
        raise ValueError("仓库未明确启用维护模式")
    from baton import initialization, scan, session
    from baton.bootstrap import main as baton_main
    from baton.config import load
    info = remote_info(policy, host)
    config_path = host.CONFIG / "publish-baton.toml"
    config = load(config_path)
    invocation = session.create(config, repo=policy["id"])
    if invocation.repo.owner.lower() != info["publisher"].lower():
        raise ValueError("发布配置 owner 不是当前真实 GitHub actor，不能制造 owner 授权")
    initialization.prepare(config)
    session.bind(invocation)
    path = invocation.dirs.state / "remote-scan.json"
    host.write_text(invocation.dirs.ctx / "maintenance-scope.md",
        "本次只维护 canonical GitHub 默认分支，不读取或修改原工作区。允许路径：\n"
        + "\n".join("- " + name for name in policy["allowed_paths"])
        + "\n回归用例优先加入冻结测试文件：" + ", ".join(name for cmd in policy["validation"]["commands"] for name in cmd.get("test_files", []))
        + "\n禁止改 CI、hooks、指令、凭据、部署、数据库迁移或权限；不作 force push。"
        "\n宿主通过离线沙箱中的冻结 argv 验证，再负责 push／PR；模型没有 GitHub 权限。"
        "\n模型环境不提供项目依赖或网络，不安装包、不运行联网测试、不越界找 .venv；"
        "可解释建议测试，未运行的测试明确标出，由宿主给出真实结果。保留真实提交身份，不加 AI 署名。\n")
    receipt = json.loads(path.read_text()) if path.exists() else {}
    if receipt.get("status") == "blocked" or (invocation.dirs.state / "local-permission-block.json").exists():
        return {"repository": policy["id"], "status": "blocked", "attempted": False, "reason": "已有权限拒绝，任务冻结"}
    deployments = deployment_results(policy, invocation, receipt.get("issue"), host)
    if receipt.get("issue"):
        host.write_text(invocation.dirs.ctx / "local-instructions.md", host.instruction_context(policy))
        live_issue = gh_json(host, "issue", "view", str(receipt["issue"]), "--repo", info["nameWithOwner"], "--json", "state")
        if live_issue.get("state") == "CLOSED":
            receipt["last_closed_issue"] = receipt.pop("issue")
            if "filing_intent" in receipt:
                receipt["completed_filing_intent"] = receipt.pop("filing_intent")
            receipt.pop("draft", None)
            host.write_json(path, receipt)
            return {"repository": policy["id"], "status": "issue_closed", "issue": receipt["last_closed_issue"], "deployments": deployments}
        if live_issue.get("state") != "OPEN":
            raise RuntimeError("不能确认维护 issue 的实际状态，本轮不执行")
    if not receipt.get("issue") and not receipt.get("filing_intent"):
        head = prepare_clone(policy, invocation, host, info)
        instructions = host.instruction_context(policy)
        context = invocation.dirs.ctx / "local-instructions.md"
        same_input = (receipt.get("head") == head and receipt.get("status") == "reviewed"
                      and context.exists() and context.read_text() == instructions)
        pending_draft = same_input and receipt.get("source_kind") == "remote-default" and receipt.get("draft")
        if not pending_draft:
            if not force and same_input and time.time() - receipt.get("time", 0) < interval_hours * 3600:
                return {"repository": policy["id"], "status": "unchanged_recently_reviewed", "deployments": deployments}
            host.write_text(context, instructions)
            areas = policy.get("scan_areas") or ["."]
            index = int(receipt.get("next_area", 0)) % len(areas)
            outcome, draft = scan.scan_area(invocation, index, areas[index])
            receipt = {"source_kind": "remote-default", "head": head, "outcome": outcome, "draft": draft,
                       "time": time.time(), "next_area": index + 1, "status": "failed"}
            if outcome and "permission_denied" in outcome:
                receipt["status"] = "blocked"
            elif outcome and (outcome.startswith("SCAN: none") or (outcome.startswith("SCAN: found") and draft)):
                receipt["status"] = "reviewed"
            host.write_json(path, receipt)
            if not draft or receipt["status"] != "reviewed":
                return {"repository": policy["id"], "deployments": deployments, **receipt}
    issue = file_finding(policy, invocation, receipt, path, host, info)
    # 使用既有 scheduled child：保留依赖门禁并恢复 open PR，不用会跳过 blocker 的手动强制 issue。
    code = baton_main(["--config", str(config_path), "--repo", policy["id"], "--serve-child", "--issue", issue])
    session.bind(invocation)
    deployments = deployment_results(policy, invocation, issue, host)
    status = "maintenance_tick_finished" if code == 0 else "waiting" if code in (75, 80, 81) else "failed"
    return {"repository": policy["id"], "status": status,
            "issue": issue, "tick_returncode": code, "deployments": deployments}
