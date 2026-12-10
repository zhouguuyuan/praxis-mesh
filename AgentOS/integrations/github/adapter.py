"""GitHub 适配：**能力协商优先**——拿不到 `gh` 就报 `UNAVAILABLE`，⛔ 不编造状态。

⭐ 用户设计 §4.2：不同工具能力不同，不能假设同一套 Team/Hook/会话机制。
GitHub 这一侧同样：没装 CLI、没登录、仓库没远端，都是**不同的**不可用原因，必须分开报。

⛔ 只读（view/checks）。⛔ 不自动建 PR、不评论、不合并——那些是对外动作。
"""
from __future__ import annotations

import json
import shutil
import subprocess

from AgentOS.core.errors import AgentOSError

_FIELDS = {"pr": "number,title,state,isDraft,headRefName,baseRefName,mergeable,url",
           "issue": "number,title,state,url"}


def capabilities() -> dict:
    """`{available, gh, reason}`；`available=False` 时其余调用一律返回 UNAVAILABLE。"""
    binary = shutil.which("gh")
    if not binary:
        return {"available": False, "gh": "", "reason": "未安装 gh CLI ⇒ GitHub 能力不可用"}
    try:
        version = subprocess.run([binary, "--version"], check=True, capture_output=True,
                                 text=True, timeout=10).stdout.splitlines()[0]
    except (OSError, subprocess.SubprocessError, IndexError) as exc:
        return {"available": False, "gh": binary,
                "reason": f"gh --version 失败：{type(exc).__name__}"}
    return {"available": True, "gh": binary, "version": version, "reason": ""}


def _run(cwd: str, *args: str, timeout: int = 30) -> dict:
    binary = shutil.which("gh")
    if not binary:
        return {"available": False, "status": "UNAVAILABLE",
                "reason": "未安装 gh CLI"}
    try:
        completed = subprocess.run([binary, *args], cwd=cwd, check=False,
                                   capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"available": True, "status": "ERROR",
                "reason": f"{type(exc).__name__}: {exc}"}
    if completed.returncode != 0:
        return {"available": True, "status": "ERROR",
                "reason": (completed.stderr or completed.stdout).strip()[:400],
                "exit_code": completed.returncode}
    return {"available": True, "status": "OK", "payload": completed.stdout}


def pr_view(cwd: str, number: int) -> dict:
    if not isinstance(number, int) or number <= 0:
        raise AgentOSError("PR 编号必须是正整数")
    result = _run(cwd, "pr", "view", str(number), "--json", _FIELDS["pr"])
    if result["status"] == "OK":
        try:
            result["payload"] = json.loads(result["payload"])
        except json.JSONDecodeError:
            return {"available": True, "status": "ERROR", "reason": "gh 输出不是 JSON"}
    return result


def issue_view(cwd: str, number: int) -> dict:
    if not isinstance(number, int) or number <= 0:
        raise AgentOSError("Issue 编号必须是正整数")
    result = _run(cwd, "issue", "view", str(number), "--json", _FIELDS["issue"])
    if result["status"] == "OK":
        try:
            result["payload"] = json.loads(result["payload"])
        except json.JSONDecodeError:
            return {"available": True, "status": "ERROR", "reason": "gh 输出不是 JSON"}
    return result


def pr_checks(cwd: str, number: int) -> dict:
    """CI 检查读数：⛔ 不把「命令跑通」当「检查通过」，逐条保留 gh 的 state。"""
    if not isinstance(number, int) or number <= 0:
        raise AgentOSError("PR 编号必须是正整数")
    return _run(cwd, "pr", "checks", str(number), "--json",
                "name,state,bucket,link")
