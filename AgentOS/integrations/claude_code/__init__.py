"""AgentOS 的 Claude Code 适配件。

- `adapter`：当前 agent 标识与交接快照路径（⛔ 业务层不直接读客户端环境）。
- `session_brief`：SessionStart 的在飞 Mission 摘要（只读、≤8 行、失败静默）。
Hook 只负责生命周期通信与任务片隔离；验收判据由 CLI/CI 的业务实现给出。
⛔ 不要在 Hook 里判完成或改状态。
"""
from pathlib import Path
from typing import Mapping


def temporary_environment(
    env: Mapping[str, str], home: str | None = None, *, prepare: bool = False,
) -> dict[str, str]:
    """临时路由只补默认值；不改变持久状态，启动进程时才创建私有目录。"""
    result = dict(env)
    host = Path(home or result.get("AGENTOS_HOME") or "~/.claude/AgentOS")
    default = str(host.expanduser().absolute() / "tmp")
    result.setdefault("CLAUDE_CODE_TMPDIR", default)
    result.setdefault("TMPDIR", result["CLAUDE_CODE_TMPDIR"])
    if prepare:
        for raw in dict.fromkeys((result["CLAUDE_CODE_TMPDIR"], result["TMPDIR"])):
            path = Path(raw)
            if not raw or not path.is_absolute():
                raise ValueError(f"AgentOS 临时目录必须是非空绝对路径：{raw!r}")
            try:
                path.mkdir(mode=0o700, parents=True, exist_ok=True)
            except OSError as exc:
                raise OSError(f"无法创建 AgentOS 临时目录 {path}：{exc}") from exc
    return result


from AgentOS.integrations.claude_code import adapter, session_brief  # noqa: E402,F401
