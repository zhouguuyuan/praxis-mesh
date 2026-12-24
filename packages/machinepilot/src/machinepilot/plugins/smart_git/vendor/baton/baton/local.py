# Modified for MachinePilot (2026): local maintenance and platform integration; see THIRD_PARTY.md.
"""本机部署的限制：复用 Baton 状态、Claude 原生沙箱和现有 guard。"""
import json
import math
import os
from pathlib import Path
import subprocess
import time


def enabled():
    return os.environ.get("GIT_STEWARD_LOCAL") == "1"


def cost_path(state):
    return Path(state, "local-cost-" + time.strftime("%F") + ".json")


def cost(state):
    path = cost_path(state)
    if not path.exists():
        return {"known_usd": 0.0, "unknown_calls": 0}
    data = json.loads(path.read_text())
    if not isinstance(data.get("known_usd"), (int, float)) or not math.isfinite(data["known_usd"]):
        raise ValueError("本机用量记录损坏，停止新增调用")
    return data


def record_cost(result):
    from . import session, statefile
    state = session.resolve().config.paths.state
    with statefile.locked(state):
        data = cost(state)
        amount = result.get("total_cost_usd")
        if isinstance(amount, (int, float)) and math.isfinite(amount) and amount >= 0:
            data["known_usd"] += amount
        else:
            data["unknown_calls"] += 1
        statefile.replace(cost_path(state), json.dumps(data) + "\n")


def settings(req, original):
    """合并上游 guard；只作用于本服务子进程，不改用户／业务仓库设置。"""
    from . import session
    invocation = session.resolve()
    data = json.loads(Path(original).read_text())
    permissions = data.setdefault("permissions", {})
    permissions["defaultMode"] = "dontAsk"
    deny = permissions.setdefault("deny", [])
    for rule in ("Agent", "WebFetch", "WebSearch", "Bash(git push *)", "Bash(gh *)",
                 "Bash(curl *)", "Bash(wget *)"):
        if rule not in deny:
            deny.append(rule)
    home = Path.home()
    private = [str(home / p) for p in (".ssh", ".config/gh", ".local/share/keyrings", ".claude", ".config/git-steward", ".config/machinepilot")]
    for path in private:
        for rule in (f"Read(/{path}/**)", f"Edit(/{path}/**)"):
            if rule not in deny:
                deny.append(rule)
    data["attribution"] = {"commit": "", "pr": "", "sessionUrl": False}
    data["enableArtifact"] = False
    data["disableWorkflows"] = True
    data["disableClaudeAiConnectors"] = True
    data["disableBundledSkills"] = True
    allowed = [str(req.cwd), str(req.scratch), str(invocation.dirs.ctx)]
    common = subprocess.run(
        ["git", "-C", str(req.cwd), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        capture_output=True, text=True, timeout=10,
    )
    if common.returncode == 0:
        git_dir = Path(common.stdout.strip()).resolve()
        if git_dir.is_relative_to(invocation.config.paths.state.resolve()):
            allowed.append(str(git_dir))
    data["sandbox"] = {
        "enabled": True, "failIfUnavailable": True,
        "autoAllowBashIfSandboxed": False, "allowUnsandboxedCommands": False,
        "network": {"allowedDomains": [], "deniedDomains": ["*"], "strictAllowlist": True,
                    "allowAllUnixSockets": False},
        "filesystem": {"denyRead": [str(home)], "allowRead": allowed,
                       "allowWrite": allowed[:2] + allowed[3:],
                       "denyWrite": [str(invocation.config.source), str(Path(original).resolve())]},
        "credentials": {"envVars": [
            {"name": key, "mode": "deny"} for key in (
                "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN",
                "GH_TOKEN", "GITHUB_TOKEN", "SSH_AUTH_SOCK", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY",
            )]},
    }
    native = dict(getattr(invocation.repo, "env", ())).get("GIT_STEWARD_NATIVE_SANDBOX", "1")
    if native not in ("0", "1"):
        raise ValueError("GIT_STEWARD_NATIVE_SANDBOX 必须为 0 或 1")
    if native == "0" and not req.readonly and req.role != "scan":
        # 仅宿主冻结配置可显式关闭这一层；不是失败后的自动无沙箱重试。
        data["sandbox"].update(enabled=False, failIfUnavailable=False, allowUnsandboxedCommands=True)
    path = invocation.dirs.ctx / ("local-" + req.log.name + ".settings.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump(data, stream)
    return path


def prepare_git_controls(cwd):
    """CLI 启动会创建空 config.worktree；在保护基线建立前由宿主提供。"""
    from . import session
    state = session.resolve().config.paths.state.resolve()
    for flag in ("--git-common-dir", "--absolute-git-dir"):
        result = subprocess.run(["git", "-C", str(cwd), "rev-parse", "--path-format=absolute", flag],
                                capture_output=True, text=True, check=True, timeout=10)
        directory = Path(result.stdout.strip()).resolve()
        if not directory.is_relative_to(state):
            raise RuntimeError("拒绝初始化非本服务 owned Git 控制目录")
        path = directory / "config.worktree"
        if path.is_symlink():
            raise RuntimeError("config.worktree 不能是符号链接")
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
        except FileExistsError:
            continue
        os.close(fd)


def review_diff(req):
    """只读模型无 Bash；由宿主提供精确 diff，而非要求它越界取得 Git 数据。"""
    from . import session, statefile
    invocation = session.resolve()
    result = subprocess.run(["git", "-c", "core.fsmonitor=false", "-C", str(req.cwd), "diff",
                             "--no-ext-diff", "--no-textconv", "--no-renames", invocation.repo.base_ref + "...HEAD"],
                            capture_output=True, check=True, timeout=20)
    if len(result.stdout) > 8 * 1024**2:
        raise ValueError("评审 diff 超过 8 MiB，不截断或假装完整评审")
    path = invocation.dirs.ctx / ("local-" + req.log.stem + ".diff")
    statefile.replace(path, result.stdout.decode(), mode=0o600)
    return path


def freeze_permissions(req, *, reason="permission_denied"):
    """真实权限／沙箱拒绝锁存到既有仓库状态；下一轮不能绕过重放。"""
    from . import session, statefile
    path = session.resolve().dirs.state / "local-permission-block.json"
    statefile.replace(path, json.dumps({"role": req.role, "log": str(req.log), "time": time.time(),
                                       "reason": reason}) + "\n", mode=0o600)


def before_push(wt, ref, *, lease=None):
    """每次实际 push（包括恢复重试）消费冻结 hook，绑定同一干净 HEAD。"""
    from . import session
    invocation = session.resolve()
    repo = invocation.repo
    source, _, destination = ref.partition(":")
    destination = destination.removeprefix("refs/heads/") if destination else source
    if lease is not None or destination == repo.base_branch:
        raise ValueError("本机维护禁止 force push 和直接推默认分支")
    worktree = Path(wt).resolve(strict=True)
    root = invocation.dirs.worktrees.resolve()
    if worktree == root or not worktree.is_relative_to(root) or "publish" not in root.parts:
        raise ValueError("只能发布 owned 远端维护 worktree")
    if (invocation.dirs.state / "local-permission-block.json").exists():
        raise ValueError("任务已有权限拒绝，禁止发布")
    def git(*args):
        return subprocess.check_output(["git", "-C", str(worktree), *args], timeout=20).strip()
    head = git("rev-parse", "HEAD")
    if git("rev-parse", source) != head or git("diff", "--no-ext-diff", "--no-textconv", "HEAD"):
        raise ValueError("发布对象不是当前干净的候选 HEAD")
    expected = ("https://github.com/" + repo.gh_repo + ".git").encode()
    if git("remote", "get-url", "--push", "origin") != expected:
        raise ValueError("发布 remote 不是 canonical GitHub 目标")
    hook = repo.verify_hook
    if not hook:
        raise ValueError("没有宿主验证入口，不能发布")
    result = subprocess.run([str(hook), str(worktree), repo.base_ref], capture_output=True, timeout=650,
                            preexec_fn=output_limit)
    if result.returncode != 0:
        raise ValueError("宿主验证失败；本次不 push，检查仓库验证日志")
    if git("rev-parse", "HEAD") != head or git("diff", "--no-ext-diff", "--no-textconv", "HEAD"):
        raise ValueError("验证后候选发生变化，本次不 push")


def output_limit():
    """限制子进程单文件输出；超限会真实失败，而不是截断后伪装成功。"""
    import resource
    size = 5 * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_FSIZE, (size, size))


def worker_env(env):
    env = dict(env)
    for key in ("GH_TOKEN", "GITHUB_TOKEN", "SSH_AUTH_SOCK", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY",
                "CLAUDECODE", "CLAUDE_CODE_SESSION", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_PARENT_SESSION"):
        env.pop(key, None)
    env["CLAUDE_CODE_DISABLE_BACKGROUND_TASKS"] = "1"
    # owned clone 已由宿主写入真实身份；模型 Git 不读取 HOME 的全局配置／凭据 helper。
    env["GIT_CONFIG_GLOBAL"] = "/dev/null"
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    return env
