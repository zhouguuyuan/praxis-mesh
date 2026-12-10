"""AgentOS 通用错误语义（`core/` 只放跨领域复用的基础机制）。"""
from __future__ import annotations


class AgentOSError(ValueError):
    """输入不合法 / 状态推进不允许 / 用法错误。

    ⛔ 与「判词失败」区分：判词失败是 `finalize` 的**正常输出**（结构化缺口 + 非零退出），
    不是异常。把两者混成一个异常，会让「没做完」看起来像「程序坏了」。
    """
