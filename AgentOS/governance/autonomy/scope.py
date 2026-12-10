"""自主范围：**哪些事 agent 自己定、哪些必须由人裁定**。

⭐ 这条不是新加的规矩，而是把既有裁定（全局 `~/.claude/CLAUDE.md::§3/§5/§7`、
本仓 `AGENTS.md::决策边界`）变成**可查询的机器读数**，让会话不必凭记忆猜。

判据只有一条：**答案由谁裁定**——
- 由数据/证据裁定 ⇒ agent 自决（怎么实现、放哪、用什么依赖、跑不跑）；
- 由用户的偏好/风险承受/资源裁定 ⇒ 上抛。

⛔ 本模块不是权限系统，不拦截任何工具调用（2026-09-12 用户已裁定弃用 PreToolUse 硬拦）。
它只回答「这件事该不该问」，被问到时给出同一份答案。
"""
from __future__ import annotations

#: 实干家倾向统一提示词（在 Controller、Planner 等多处投影复用）。
DOER_DIRECTIVE = (
    "落实实干家倾向：有未完成的就想办法去完成，有 block 的就去 unblock，"
    "有 unknown 的就去补齐；严禁老在重复汇报未完成而无实际工程动作。"
)

#: Stop Hook 阻断早退提示词。
STOP_GATE_DOER_DIRECTIVE = (
    "落实完成驱动执行协议：任务尚未完全完成，存在未勾选项或未闭环缺口。"
    "严禁以汇报代替解决，请继续执行直至全部完成。"
)

#: `ESCALATE` = 必须用户裁定；`SOLO` = agent 自决。
TABLE = {
    "spend":            ("ESCALATE", "花钱"),
    "go_live":          ("ESCALATE", "真钱上线 / 改变实盘行为"),
    "deploy":           ("ESCALATE", "部署（用户说「部署」才做）"),
    "change_red_line":  ("ESCALATE", "改红线本体"),
    "commit":           ("ESCALATE", "实际 commit / push（用户明确要求才做）"),
    "delete_branch":    ("ESCALATE", "删除分支 / worktree（先列对象与影响并征得同意）"),
    "physical_move":    ("ESCALATE", "物理搬迁 / 删除目录（先列改动集）"),
    "write_code":       ("SOLO", "实现、修 bug、接线、补 producer"),
    "run_tests":        ("SOLO", "跑测试与只读核验"),
    "choose_design":    ("SOLO", "方案取舍 / 文件落位 / 依赖选择"),
    "write_doc":        ("SOLO", "同步唯一文档宿主"),
    "open_dissent":     ("SOLO", "提出质疑（advisory 或 blocking）"),
    "refuse_goal":      ("SOLO", "判定目标不可达并停手上报（这是发现，不是请示）"),
    "unblock":          ("SOLO", "技术阻塞攻坚：排查依赖缺失、断点未连、接口不兼容或校验失败并主动 unblock，常规技术问题自主攻坚，严禁挂起观望"),
    "resolve_unknown":  ("SOLO", "未知属性/事实补齐：深入源码、真实调用与权威记录查实补齐 unknown，把未知变成确凿事实，严禁以 unknown 为由停摆"),
    "ship_incomplete":  ("SOLO", "推进未完成项：以交付落盘代码、有效测试和确凿数据为唯一目标，严禁老在重复汇报未完成而无实际工程动作"),
    "investigate":      ("SOLO", "信息不足时深入代码上下文、文档与实验独立调查，缩小问题范围并形成明确结论"),
    "execute_subtask":  ("SOLO", "连续执行子任务：完成一个子任务后立即自动进入下一个，严禁以子任务完成为由提前交出控制权"),
    "stall_on_audit":   ("ESCALATE", "以审代干、老在重复汇报未完成而无实际动作（严重违纪，必须立即整改并转向实际交付）"),
}


def _key(action: str) -> str:
    """归一化：`Go-Live` / `go live` / `go_live` 是同一条目。"""
    return "".join(ch for ch in str(action or "").strip().lower().replace("-", "_")
                   .replace(" ", "_") if ch != "_")


_INDEX = {_key(key): key for key in TABLE}


def decide(action: str) -> dict:
    """⭐ 查不到 ≠ 可以自决：未列入闭集 ⇒ `UNKNOWN`，按判据回头问「谁裁定」。"""
    key = _key(action)
    canonical = _INDEX.get(key)
    if canonical is None:
        return {"action": str(action or "").strip(), "verdict": "UNKNOWN",
                "why": ("未列入自主范围闭集 ⇒ 不得默认按「由数据裁定」自决；"
                        "先按判据回答「答案由谁裁定」，未知就上抛")}
    verdict, why = TABLE[canonical]
    return {"action": canonical, "verdict": verdict, "why": why}


def table() -> list[dict]:
    return [{"action": k, "verdict": v, "why": w} for k, (v, w) in sorted(TABLE.items())]
