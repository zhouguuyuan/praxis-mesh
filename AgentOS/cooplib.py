#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""cooplib · 协作协议 v2 的共享原语（工具中立 · 只用标准库）。

本件是**库**（⛔ 不做 argparse），被 `coop.py` / `progress.py` / `coop_init.py` / `selftest.py` 共用。

落地形态（相对 coop 目录 `<项目根>/coop/`）：

    sessions/<会话id>/CARD.md    名片／自我介绍 ＋ 存活信标（⭐ **判活只读它的 fs mtime**，⛔ 不收自述）
    sessions/<会话id>/inbox/     收件箱（**一消息一文件**，⛔ 禁单文件 mbox；**任何人可写**）
    sessions/<会话id>/read/      已消费（**只有本人能动**）
    sessions/<会话id>/overdue/   未读超长 TTL 被回收器移入（只报告，⛔ 不删）
    sessions/<会话id>/outbox.log 发件历史（**单写者 append-only** ⇒ 收件方 GC 毁不掉它）
    sessions/tmp/                投递中转（写唯一名 → `os.replace` 进对方 inbox/）
    checkpoints/<sha256>.json    Claude Code session_id 检查点（原 ID 存在文档内；跨 session 可发现）
    handoffs/<sha256>.json       root HANDOFF 文档登记（过期时与托管正文一并删除）
    handoffs/documents/<sha256>.md  已登记 handoff 的唯一消费路径
    <组>/TODO.md                 条目定义（**只追加**：ID / 类 / 一句话 / 判据 / 消费者）
    <组>/LEASE.log               状态日志（**只追加**，JSONL）—— ⭐ **当前态 = 它的派生视图**
    <组>/WORKLOG.md              工作记录（只追加）
    <组>/VERDICT-<ID>.md         判词件（组级终止条件 ② 读它）

⭐ **一个会话 = 一个文件夹**（`sessions/<会话id>/`）：名片与邮箱**同在里面** ⇒ 销毁 / 备份 / 交接
  都只跑一个地方。⛔ 不许把名片与邮箱拆成两个顶层（那正是本件 v2.1 合并掉的老形状）。
  ⚠️ 会话文件夹**只在空箱时才销毁**：未读信 ⛔ 绝不随文件夹一起消失（见 `coop.py gc`）。

⭐ 四条承重不变量（改本件前先读）：

  ① **态只认 `LEASE.log`**：`TODO.md` 里手写的任何状态字**一律不算数**（只作「遗留态行」告警印出）。
  ② **判据 = 日志行序**（`O_APPEND` 单次追加的先后），⛔ **不按记录里的 `at` 排序** —— 免钟差陷阱。
  ③ **时刻只取自 fs mtime 与工具的现读时钟**，⛔ 绝不采信会话自报的时刻串。
  ④ **写权按目录分**：别人只能写你的 `inbox/`；你的 `read/` / `overdue/` / `outbox.log` / 名片
     **只有本人能写**（回收器对 `inbox/` 的唯一权力是「移进 overdue/ 并报告」，⛔ 不删、⛔ 不代答）。

⚠️ 追加与替换是**两种**写入，各有其不可替代的理由（⛔ 不要互相挪用）：

  · `append_line()`：**只追加**（日志 / outbox）。`O_APPEND` 单次写；并发追加者不交错。
  · `atomic_write()`：**整体替换**（名片）。temp ＋ `os.replace` ⇒ 崩溃只留旧的完整件。
  · `deliver()`：**移动入箱**（消息）。`tmp/` 写唯一名 → `os.replace` 进 `inbox/`（同挂载点内原子）。
"""

from __future__ import annotations

import contextlib
import datetime as _datetime
import fcntl
import hashlib
import fnmatch
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

# progress/selftest 等直接脚本仍会以顶层 cooplib 导入本库。
if __package__ in (None, ""):
    # canonical tools/agentos/ 下执行时，仓根是两个祖先；兼容入口 resolve()
    # 后仍指向 canonical，故两种入口共享同一 import 根。
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from AgentOS.core import persistence
from AgentOS.core.errors import AgentOSError

# ── 常量 ────────────────────────────────────────────────────────────────────────

SCHEMA = 2
LOG_NAME = "LEASE.log"
SESSIONS_DIR = "sessions"      # 会话池：一个顶层，一个会话一个文件夹
SESSIONS_TMP = "tmp"           # 投递中转（⛔ 不是会话：会话 id 必带 `-短后缀`，撞不上）
SESSIONS_ATTIC = "attic"       # 信箱归档位（⛔ 不是会话，同 `tmp/`：会话 id 必带 `-短后缀`）
CHECKPOINTS_DIR = "checkpoints" # 可跨 sessions/<sid>/ 销毁而保留的 Claude 会话检查点
DEFAULT_CHECKPOINT_TTL_DAYS = 30.0
CHECKPOINT_SESSION_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
CHECKPOINT_FIELDS = {
    "goal": str,
    "scope": str,
    "completed": list,
    "remaining": list,
    "decisions": list,
    "touched_paths": list,
    "verification": list,
    "next_prompt": str,
}
CHECKPOINT_OPTIONAL_FIELDS = {
    "resumed_from_session_id": str,
    "mission_id": str,
    "task_id": str,
    "evidence": list,
}
CHECKPOINT_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
HANDOFFS_DIR = "handoffs"
HANDOFF_NAME_RE = re.compile(r"^HANDOFF-[A-Za-z0-9._-]+\.md$")

ARCHIVE_DIR = "archive"        # 组归档区：⭐ 已**终局**的组**整体**搬进来（⛔ 不是组：组必含 `TODO.md`）
ARCHIVE_INDEX = "INDEX.md"     # 归档索引：一行一条已解决任务（⭐ 机器现算，⛔ 不手写、⛔ 不追加）
GROUPS_RESERVED = (ARCHIVE_DIR,)   # 顶层保留名：⛔ 组不许叫 `archive`（会与归档区撞名）
                               #    ⭐ 存在的理由：`overdue/` 只报告不删 ⇒ 若信永远留在会话文件夹里，
                               #    该文件夹就被**永久钉死**（`drop-session` 要求三格皆空）。归档位把
                               #    **信**与**文件夹**解耦：信搬走（只增不删），文件夹才谈得上销毁。
CARD_NAME = "CARD.md"          # 名片／自我介绍（⭐ 判活只读它的 fs mtime）
MAIL_SUBDIRS = ("inbox", "read", "overdue")
OUTBOX_NAME = "outbox.log"

#: 消息类型 = **闭集**。闭集外的值 ⇒ 报错，且**不得落盘半条消息**。
MSG_TYPES = ("claim", "handoff", "question", "answer",
             "review-request", "review-result", "blocked", "done")
#: 这几种必须带**指针**（`--point 文件::锚点`）—— 没有位置的话对方既核不了也否不了。
POINT_REQUIRED = ("handoff", "review-request", "blocked")

#: 租约 TTL：**分钟级**。⛔ 不是分布式后端那套 2–40s —— agent 会话重启成本高，秒级 TTL 会把活人判死。
DEFAULT_TTL_MIN = 20.0
DEFAULT_READ_TTL_DAYS = 7.0     # `read/` 保留期（超期由 GC 清）
DEFAULT_OVERDUE_TTL_MIN = 1440.0  # `inbox/` 未读超期 ⇒ 移 `overdue/` 并报告（⛔ 不删）
DEFAULT_STALE_MAIL_MIN = 120.0  # 发出超期而无回信 ⇒ 回收器报 `stale-mail`（⛔ 只报告）
DEFAULT_TMP_TTL_MIN = 60.0      # 投递中途被打断留下的 `sessions/tmp/` 孤儿
ROOT_DOC_BUDGET = 32 * 1024     # Codex `project_doc_max_bytes` 默认 32768：根指令文件**静默截断**

ENTRY_RE = re.compile(r"^####\s+(\S+)")
TYPE_RE = re.compile(r"^-\s+\*\*类\*\*[：:]\s*(.+?)\s*$")
CONSUMER_RE = re.compile(r"^-\s+\*\*消费者\*\*[：:]\s*(.+?)\s*$")
#: 通用栏目行：`- **键**：值`（键后允许一个括号注解，如 `- **判据**（可复跑…）：…`）
FIELD_RE = re.compile(r"^-\s+\*\*(?P<k>[^*]+?)\*\*\s*(?:\([^)]*\)|（[^）]*）)?\s*[：:]\s*(?P<v>.*?)\s*$")
WORK_TYPES = ("N", "W", "C", "V", "G")
#: ⭐ 六个桶 —— 每桶都必须有**产生点**（`fold` 里能折出来的态词）。
#: ⛔ 曾经多两格（`waiting-on` / `needs-decision`）：`classify` 认得它们，而 `fold` 里
#: **没有任何 op 能产生** ⇒ 结构上永远为 0 的死格（只印不判 = 装饰，见 PROTOCOL §12.14）。
#: 「等依赖」由 `claim` 的依赖门禁表达（拒认领），不需要一个态；「等裁决」= `block` 指向人。
BUCKETS = ("closed", "open", "in-flight", "review", "blocked", "unknown")

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
#: 旧协作会话保留「名字＋短随机后缀」；Claude Code 接入使用其原始 UUID session_id。
SID_RE = re.compile(r"^(?:[A-Za-z][A-Za-z0-9._-]{0,47}-[0-9a-f]{4,12}|[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12})$")
STAMP_RE = re.compile(r"^\d{8}T\d{6}Z$")
MSG_NAME_RE = re.compile(r"^(?P<stamp>\d{8}T\d{6}Z)-(?P<from>[A-Za-z0-9._-]+)-(?P<seq>\d{4})\.md$")

# ⭐ 过程件白名单 ＋ **每件点名它的消费者**（没有读者的产物 = 装饰 ⇒ 删掉，或给它一个消费者）。
#    `coop.py doctor` 拿**这张核心表 ∪ 项目自有的 `EXTENSIONS.tsv`** 对盘：两处都没有的 `.md`
#    形态一律印 `⚠️ 无消费者`。
#    ⛔ 本表**只收本套件机制自有的件名**（名字由工具写死、项目挑不了，例：`VERDICT-<ID>.md`
#    是 `close` 默认写、`progress.py` 终止条件 ② 现读的那一件）。项目自有的过程件
#    （判决 / 契约 / 提案 / 复盘 / 看板之类）**一律不内置** ⇒ 由项目在 `EXTENSIONS.tsv` 里声明。
#    形态里的 `<...>` 是占位符，匹配时按 `*` 处理（`VERDICT-<ID>.md` ⇒ `VERDICT-*.md`）。
ARTIFACT_CONSUMERS: dict[str, str] = {
    "GOAL.md":              "组内会话（开工前读边界与判据）",
    "TODO.md":              "progress.py（现算分母）＋ 认领者（取条目）",
    "LEASE.log":            "progress.py / coop.py（折出当前态与代际号）",
    "WORKLOG.md":           "接管者（接班三步第 2 步）＋ 下一条的认领者",
    "VERDICT-<ID>.md":      "coop.py close（默认写它）＋ progress.py（组级终止条件 ② 现读件在不在）",
    "PROTOCOL.md":          "所有会话（协议正文）",
    "README.md":            "人（唯一的人读入口）",
    "sessions/<会话id>/CARD.md": "回收器 ＋ 进度条（存活读数：谁在跑 / 上次心跳 / 当前条目）",
    "sessions/<会话id>/inbox/": "收件人本人（`drain` / `peek`）；回收器只读 mtime 做超期搬移",
    "sessions/<会话id>/read/":  "收件人本人（回执与复盘）",
    "sessions/<会话id>/outbox.log": "发件人本人 ＋ 回收器（`stale-mail` 读数）",
    "AGENTS.template.md":   "`coop_init.py`（项目根**没有** `AGENTS.md` 时用它生成一份）",
    "INDEX.md":             "人＋接管者（归档一览：一行一条已解决任务 —— 组 / 条目 / 一句话 / 收口日期 / 判决件）",
}

#: **项目自有**过程件的声明文件：`<coop>/EXTENSIONS.tsv`，逐行 `形态<TAB>消费者`。
EXTENSIONS_NAME = "EXTENSIONS.tsv"


def artifact_glob(form: str) -> str:
    """形态 → 匹配式：`<...>` 占位符按 `*` 处理（`VERDICT-<ID>.md` ⇒ `VERDICT-*.md`）。"""
    return re.sub(r"<[^<>]*>", "*", form)


def artifact_has_consumer(name: str, forms) -> bool:
    """文件名 `name` 是否被 `forms` 里某个形态覆盖（⛔ 粒度＝**文件名**，与 `doctor` 一致）。"""
    return any(fnmatch.fnmatchcase(name, artifact_glob(f)) for f in forms)


def read_extensions(coop: Path) -> dict[str, str]:
    """读**项目自有**的过程件形态（`<coop>/EXTENSIONS.tsv`，逐行 `形态<TAB>消费者`）。

    `#` 行与表头行忽略（与 `L3.tsv` 同形）。⛔ 本器**不理解**项目的语义，只把形态并进白名单，
    让 `doctor` 不把项目自有的件报成「无消费者」。文件不存在 ⇒ `{}`（＝只有核心表），
    **不得**报错。可回退：删掉该文件即回到核心表。
    """
    f = coop / EXTENSIONS_NAME
    if not f.is_file():
        return {}
    out: dict[str, str] = {}
    for line in f.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        parts = [p.strip() for p in s.split("\t")]
        if len(parts) < 2 or parts[1].lower() in ("消费者", "consumer"):
            continue
        out[parts[0]] = parts[1]
    return out


# ── 基础 ────────────────────────────────────────────────────────────────────────


def now() -> float:
    """现读时钟（epoch 秒）。⚠️ 它是**工具**的读数，⛔ 不是会话的自报。"""
    return time.time()


def utc_iso(t: float | None = None) -> str:
    """UTC ISO-8601（秒精度，带 `Z`）。⚠️ 标 UTC 就别按本地钟去减它。"""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now() if t is None else t))


def stamp_of(t: float | None = None) -> str:
    """`YYYYmmddTHHMMSSZ`（**定宽**压缩 UTC 时刻 ⇒ 字典序 = 时间序）。"""
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now() if t is None else t))


def ttl_min(arg: float | None = None) -> float:
    """租约 TTL（分钟）：命令行 > 环境变量 `COOP_TTL_MIN` > 默认 `DEFAULT_TTL_MIN`。

    ⚠️ **不带任何参数时行为与默认逐位一致** —— 可覆盖是为了自测与项目调参，⛔ 不是为了常改。
    """
    if arg is not None:
        return float(arg)
    env = os.environ.get("COOP_TTL_MIN")
    if env:
        with contextlib.suppress(ValueError):
            return float(env)
    return DEFAULT_TTL_MIN


def sanitize(name: str) -> str:
    """组名 / 路径段 → 安全。⛔ 拒绝路径分隔符、`.开头`、空、超长。"""
    if not NAME_RE.match(name or ""):
        raise ValueError(f"非法名：{name!r}（只允许 `[A-Za-z0-9][A-Za-z0-9._-]{{0,63}}`）")
    return name


def new_session_id(name: str) -> str:
    """名字 ＋ **短随机后缀**。后缀只防重名，⛔ 不承担识别作用（识别靠名字部分）。"""
    sanitize(name)
    return f"{name}-{uuid.uuid4().hex[:4]}"


def weak_session_id(sid: str) -> bool:
    """弱会话名（纯 uuid / 纯 hex / 无名字部分）⇒ `doctor` 报 ⚠️，⛔ 不拦（拦了会误伤历史件）。"""
    if not NAME_RE.match(sid or ""):
        return True
    return bool(re.fullmatch(r"[0-9a-f]{6,}", sid))


def resolve_coop(root: Path) -> Path | None:
    """项目根 → coop 目录。⭐ **按标记件认，不按名字认**（目录名会搬，2026-10-27 实测
    `coop/` 被搬到 `AgentOS/coop/` 后所有按名解析的命令全报「找不到 coop 目录」——一个**假原因**）。

    候选序：`<root>/coop`（历史位）→ `<root>/AgentOS/coop` → 本工具自己所在的套件根
    （`tools/` 的父目录，⭐ 最可靠：工具知道自己在哪）；直接给 coop 目录本身也认。
    标记 = `PROTOCOL.md` 与 `tools/coop.py` 同时存在。
    """
    def _is_coop(d: Path) -> bool:
        return d.is_dir() and (d / "PROTOCOL.md").is_file() and (d / "tools/coop.py").is_file()

    for cand in (root, root / "coop", root / "AgentOS" / "coop"):
        if _is_coop(cand):
            return cand
    # canonical 工具目录位于 <repo>/tools/agentos；其宿主 coop 在
    # <repo>/AgentOS/coop，不能把 tools/agentos 当作 coop。
    here = Path(__file__).resolve()
    for candidate in (here.parents[2] / "AgentOS" / "coop", here.parents[2] / "coop"):
        if _is_coop(candidate) and (candidate == root or root in candidate.parents):
            return candidate
    if any(root.glob("*/TODO.md")) or (root / LOG_NAME).is_file() or (root / SESSIONS_DIR).is_dir():
        return root
    return None


def is_archived(gdir: Path) -> bool:
    """该组是否住在归档区（`<coop>/archive/<组名>/`）。⭐ 判据＝**父目录名**，⛔ 不猜。"""
    return gdir.parent.name == ARCHIVE_DIR


def list_groups(coop: Path) -> list[Path]:
    """**活组 ＋ 归档组** —— ⭐ 本函数是**唯一的组枚举口**（⛔ 别在别处再 glob 一遍）。

    ⚠️ 归档组**必须继续被枚举**：`progress.py` 的分母、`dep_lookup` 的跨组前置、`new` 的重号
    检查、`ctx.group` 的解析都读这里 ⇒ **只搬目录不移账** = 已收口的量**凭空消失**（假绿），
    而且旧 ID 会变成「不存在」（跨组前置永远认领不了，§12.23 同病）。
    判据 = 搬前搬后 `progress.py` 的**总读数逐位不变**（`selftest.py` 正控）。
    """
    if not coop.is_dir():
        return []
    out = [d for d in coop.iterdir() if d.is_dir() and (d / "TODO.md").is_file()]
    arc = coop / ARCHIVE_DIR
    if arc.is_dir():
        out += [d for d in arc.iterdir() if d.is_dir() and (d / "TODO.md").is_file()]
    return sorted(out, key=lambda p: p.name)


def checkpoint_path(coop: Path, session_id: str) -> Path:
    """返回显式 Claude Code session_id 对应的安全、稳定检查点路径。"""
    if not isinstance(session_id, str) or not CHECKPOINT_SESSION_RE.fullmatch(session_id):
        raise ValueError("session_id must contain 1-128 ASCII letters, digits, '_' or '-'")
    return coop / CHECKPOINTS_DIR / f"{hashlib.sha256(session_id.encode()).hexdigest()}.json"


def _drop_status_entry(status_text: str, repo_root: Path, path: Path) -> str:
    """从 `git status --short` 输出里剔除 `path` 自身。

    ⭐ 检查点档案不是源码状态：`put` 写的就是这个文件，不剔掉它，**每次 put 都会把自己
    读成 DRIFT**（先拍快照后落盘 ⇒ 快照里没有它，而 `get` 时它已经在盘上）。
    """
    try:
        rel = path.resolve().relative_to(repo_root.resolve()).as_posix()
    except ValueError:
        return status_text
    prefix = rel + "/"
    kept = []
    for line in status_text.splitlines(keepends=True):
        target = line[3:].split(" -> ")[-1].strip() if len(line) > 3 else ""
        if target == rel or target.startswith(prefix):
            continue
        kept.append(line)
    return "".join(kept)


def checkpoint_source_snapshot(repo_root: Path, exclude: Path | None = None) -> dict:
    """从 Git 现读 HEAD 与工作区摘要；不把不可用读数伪装成干净。"""
    try:
        root = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, timeout=5)
        if root.returncode:
            return {"status": "UNKNOWN", "reason": "not-a-git-worktree"}
        head = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=5)
        status = subprocess.run(
            ["git", "-C", str(repo_root), "status", "--short", "--untracked-files=all"],
            capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"status": "UNKNOWN", "reason": type(exc).__name__}
    if head.returncode or status.returncode:
        return {"status": "UNKNOWN", "reason": "git-read-failed"}
    status_text = status.stdout
    if exclude is not None:
        status_text = _drop_status_entry(status_text, Path(root.stdout.strip()), exclude)
    return {
        "status": "KNOWN",
        "repo_root": root.stdout.strip(),
        "source_commit": head.stdout.strip(),
        "worktree": {
            "clean": not bool(status_text),
            "sha256": hashlib.sha256(status_text.encode("utf-8")).hexdigest(),
            "entry_count": len(status_text.splitlines()),
        },
    }


def checkpoint_revalidation(saved: dict, current: dict) -> dict:
    """比较 Git HEAD/状态摘要；MATCH 不证明脏文件或证据内容一致。

    内容核验由接手方按实际 touched_paths 与证据范围执行；本接口不读取
    这些文件，不把摘要匹配升级成内容匹配，也不拥有 Mission/Task 状态。
    """
    previous = saved.get("source_snapshot")
    if (not isinstance(previous, dict) or previous.get("status") != "KNOWN"
            or current.get("status") != "KNOWN"):
        code_state = "UNKNOWN"
    else:
        code_state = "MATCH" if all((
            previous.get("repo_root") == current.get("repo_root"),
            previous.get("source_commit") == current.get("source_commit"),
            previous.get("worktree") == current.get("worktree"),
        )) else "DRIFT"
    document = saved.get("document") or {}
    return {
        "code_state": code_state,
        "comparison_basis": "GIT_HEAD_AND_STATUS_SUMMARY",
        "content_verified": False,
        "content_scope": [],
        "mission_id": document.get("mission_id"),
        "task_id": document.get("task_id"),
        "mission_task_state": ("RECHECK_REQUIRED" if document.get("mission_id")
                                or document.get("task_id") else "NOT_LINKED"),
        "next_action": ("MATCH 仅表示 Git HEAD/状态摘要匹配，不证明源码或证据内容一致；"
                        "按本次 touched_paths 与证据范围重新读取内容；"
                        "关联 Mission/Task 时重读其真源，不采信交接摘要"),
    }


def _validate_checkpoint_document(document: dict) -> None:
    """写入、发现与回收共用最小字段合同；坏件不得作为合法过期件删除。"""
    if not isinstance(document, dict):
        raise ValueError("checkpoint document must be an object")
    missing = set(CHECKPOINT_FIELDS) - set(document)
    if missing:
        raise ValueError(f"checkpoint missing fields: {', '.join(sorted(missing))}")
    wrong = [name for name, expected in CHECKPOINT_FIELDS.items()
             if not isinstance(document[name], expected)]
    wrong.extend(name for name, expected in CHECKPOINT_OPTIONAL_FIELDS.items()
                 if name in document and not isinstance(document[name], expected))
    if wrong:
        raise ValueError(f"checkpoint fields have wrong types: {', '.join(sorted(wrong))}")
    if ("resumed_from_session_id" in document
            and not CHECKPOINT_SESSION_RE.fullmatch(document["resumed_from_session_id"])):
        raise ValueError("resumed_from_session_id is invalid")
    for name in ("mission_id", "task_id"):
        if name in document and not CHECKPOINT_REF_RE.fullmatch(document[name]):
            raise ValueError(f"{name} is invalid")


def checkpoint_file_payload(path: Path) -> dict:
    """读取合法的具名 checkpoint；身份/字段损坏或符号链接均保留供诊断。"""
    if path.is_symlink() or not re.fullmatch(r"[0-9a-f]{64}\.json", path.name):
        raise ValueError("malformed checkpoint path; preserved for inspection")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("malformed checkpoint; preserved for inspection")  # noqa: TRY004 — 保留读取接口的坏件异常合同
    session_id = payload.get("session_id")
    if (not isinstance(session_id, str) or not CHECKPOINT_SESSION_RE.fullmatch(session_id)
            or checkpoint_path(path.parent.parent, session_id).name != path.name):
        raise ValueError("checkpoint identity mismatch; preserved for inspection")
    _validate_checkpoint_document(payload.get("document"))
    return payload


def write_checkpoint(coop: Path, session_id: str, document: dict,
                     source_snapshot: dict | None = None) -> Path:
    """持久化显式摘要与可推导的源码快照；不捕获任何对话内容。"""
    _validate_checkpoint_document(document)
    path = checkpoint_path(coop, session_id)
    payload = {"session_id": session_id, "updated_at": now(), "document": document}
    if source_snapshot is not None:
        payload["source_snapshot"] = source_snapshot
    atomic_write(path, json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n")
    return path


def read_checkpoint(coop: Path, session_id: str) -> dict | None:
    path = checkpoint_path(coop, session_id)
    try:
        payload = checkpoint_file_payload(path)
    except FileNotFoundError:
        return None
    if now() - path.stat().st_mtime > DEFAULT_CHECKPOINT_TTL_DAYS * 86400:
        return None
    return payload


def list_checkpoints(coop: Path, *, limit: int = 10) -> list[dict]:
    """给新 session 做续接发现；只返回最近且未过期检查点的可选摘要。"""
    if not isinstance(limit, int) or limit < 1 or limit > 100:
        raise ValueError("checkpoint list limit must be 1..100")
    directory = coop / CHECKPOINTS_DIR
    if not directory.is_dir():
        return []
    cutoff = now() - DEFAULT_CHECKPOINT_TTL_DAYS * 86400
    found: list[tuple[float, dict]] = []
    for path in directory.iterdir():
        if not path.is_file() or not re.fullmatch(r"[0-9a-f]{64}\.json", path.name):
            continue
        try:
            payload = checkpoint_file_payload(path)
            sid = payload["session_id"]
            doc = payload["document"]
            mtime = path.stat().st_mtime
            if mtime <= cutoff:
                continue
            summary = {"session_id": sid, "updated_at": payload.get("updated_at"),
                       "goal": doc["goal"], "scope": doc["scope"],
                       "remaining": doc["remaining"], "next_prompt": doc["next_prompt"][:1000]}
            for name in ("resumed_from_session_id", "mission_id", "task_id"):
                if name in doc:
                    summary[name] = doc[name]
            source_snapshot = payload.get("source_snapshot")
            if isinstance(source_snapshot, dict):
                summary["source_commit"] = source_snapshot.get("source_commit")
                summary["source_state"] = source_snapshot.get("status", "UNKNOWN")
            found.append((mtime, summary))
        except (KeyError, TypeError, ValueError, OSError, json.JSONDecodeError):
            continue
    found.sort(key=lambda item: item[0], reverse=True)
    return [summary for _, summary in found[:limit]]


def register_handoff(coop: Path, root: Path, name: str, session_id: str, expires_at: str) -> Path:
    """登记单个仓库根 HANDOFF 文件；manifest 绑定登记时内容摘要。"""
    if not HANDOFF_NAME_RE.fullmatch(name) or Path(name).name != name:
        raise ValueError("path must be a root-level HANDOFF-*.md filename")
    if not CHECKPOINT_SESSION_RE.fullmatch(session_id or ""):
        raise ValueError("invalid session_id")
    try:
        expiry = _datetime.datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("expires-at must be ISO-8601") from exc
    if expiry.tzinfo is None:
        raise ValueError("expires-at must include a timezone")
    source = root / name
    if source.is_symlink() or source.resolve().parent != root.resolve():
        raise ValueError("handoff must be a root-level regular file")
    if source.exists() and not source.is_file():
        raise ValueError("handoff must be an existing regular file directly under project root")
    content = source.read_bytes() if source.is_file() else None
    digest = hashlib.sha256(content).hexdigest() if content is not None else ""
    key = hashlib.sha256(name.encode()).hexdigest()
    handoff_dir = coop / HANDOFFS_DIR
    stored_name = f"{key}.md"
    stored = handoff_dir / "documents" / stored_name
    manifest = handoff_dir / f"{key}.json"
    expected_expiry = expiry.timestamp()
    if manifest.exists():
        try:
            registered = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("existing handoff manifest is unreadable; preserve both copies") from exc
        if (not isinstance(registered, dict) or registered.get("name") != name
                or registered.get("session_id") != session_id
                or registered.get("expires_at") != expected_expiry
                or registered.get("stored_name") != stored_name):
            raise ValueError("handoff is already registered with different details")
        if stored.is_symlink() or not stored.is_file():
            raise ValueError("registered managed handoff is missing or unsafe")
        stored_content = stored.read_bytes()
        if (hashlib.sha256(stored_content).hexdigest() != registered.get("sha256")
                or (content is not None and stored_content != content)):
            raise ValueError("registered handoff content conflicts; preserve both copies")
        if content is not None:
            source.unlink()
        return stored
    if content is None:
        raise ValueError("handoff source is missing; restore it before retrying registration")
    stored.parent.mkdir(parents=True, exist_ok=True)
    # Keep the root source until its manifest is durable. A kill before manifest
    # publication leaves both copies, and retry validates and completes the move.
    if stored.is_symlink():
        raise ValueError("unregistered managed handoff is unsafe")
    if stored.exists():
        if not stored.is_file() or stored.read_bytes() != content:
            raise ValueError("unregistered managed handoff conflicts with source")
    else:
        atomic_write_bytes(stored, content)
    doc = {"name": name, "session_id": session_id, "expires_at": expected_expiry,
           "sha256": digest, "stored_name": stored_name}
    atomic_write(manifest, json.dumps(doc, sort_keys=True, indent=2) + "\n")
    source.unlink()
    return stored


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Atomically publish bytes using a same-directory fsynced temporary file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-", suffix=path.suffix)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def atomic_write(path: Path, text: str) -> None:
    """**整体替换**：同目录 temp ＋ fsync ＋ `os.replace` ⇒ 崩溃只留旧的完整件，⛔ 不留半状态。"""
    atomic_write_bytes(path, text.encode("utf-8"))


def append_line(path: Path, line: str) -> int:
    """**只追加**一行（`O_APPEND` 单次写）。⛔ 并发追加者不交错（Linux 常规文件）。

    ⚠️ 崩溃可能在**文件尾部**留下残句 ⇒ 读方必须**容忍尾部并计数上报**，⛔ 不许静默丢弃。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (line if line.endswith("\n") else line + "\n").encode("utf-8")
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        off = 0
        while off < len(data):                 # 短写只会在磁盘满等异常下发生
            off += os.write(fd, data[off:])
    finally:
        os.close(fd)
    return len(data)


def read_events(group_dir: Path) -> tuple[list[dict], int]:
    """→ (事件列表[**日志行序**], 坏行数)。⛔ 绝不按 `at` 重排 —— 行序即因果序。"""
    f = group_dir / LOG_NAME
    if not f.is_file():
        return [], 0
    events: list[dict] = []
    bad = 0
    for raw in f.read_text(encoding="utf-8").splitlines():
        if not raw.strip():
            continue
        try:
            o = json.loads(raw)
        except json.JSONDecodeError:
            bad += 1                          # ⚠️ 残句 / 损坏行：跳过并**计数上报**
            continue
        if isinstance(o, dict) and o.get("id"):
            events.append(o)
        else:
            bad += 1
    return events, bad


# ── 折叠：日志 → 当前态（派生视图）────────────────────────────────────────────────

def _blank(eid: str) -> dict:
    return {"id": eid, "state": "open", "gen": 0, "owner": None, "since": None,
            "last_at": None, "ttl_min": None, "ttl_min_task": None, "hb_snapshot": None,
            "reviewed_by": None, "closed_by": None, "closed_date": None, "cond": False,
            "blocked_by": None, "degraded": False, "verified": None, "verdict": None,
            "reclaim_why": None, "reclaimed_from": None,
            "void": False, "cancel_why": None,
            "n_reject": 0, "n_unknown_op": 0, "n_events": 0}


def fold(events: list[dict]) -> dict[str, dict]:
    """事件流 → `{id: 当前态}`。**当前态纯派生**：同一条日志折两次必须逐位相同。"""
    st: dict[str, dict] = {}
    for e in events:
        eid = e.get("id")
        cur = st.get(eid) or st.setdefault(eid, _blank(eid))
        cur["n_events"] += 1
        cur["last_at"] = e.get("at")
        op = e.get("op")
        if op == "new":
            # ⭐ `new` 是**协议自己的 op**，必须在此显式处理：⛔ 从前它落进 `else` ⇒ 每条条目的
            #    `n_unknown_op` 恒 ≥ 1（"不认识的 op 单列"这把尺被自己的正常事件灌满、失去鉴别力）。
            #    顺带把条目时限接上：`ttl_min_task` 从此有消费者（见 `lease_view`）。
            if e.get("ttl_min_task") is not None:
                cur["ttl_min_task"] = e["ttl_min_task"]
        elif op == "claim":
            cur["gen"] = cur["gen"] + 1 if e.get("gen") is None else int(e["gen"])
            cur["owner"], cur["state"], cur["since"] = e.get("by"), "in-flight", e.get("at")
            cur["ttl_min"], cur["hb_snapshot"] = e.get("ttl_min"), e.get("hb")
        elif op == "renew":
            cur["ttl_min"], cur["hb_snapshot"] = e.get("ttl_min"), e.get("hb")
        elif op == "release":
            cur["owner"], cur["state"] = None, "open"
        elif op == "reclaim":
            cur["gen"] = cur["gen"] + 1 if e.get("gen") is None else int(e["gen"])
            cur["reclaimed_from"], cur["reclaim_why"] = e.get("from"), e.get("why")
            cur["owner"], cur["state"] = None, "open"
        elif op == "review":
            cur["state"], cur["reviewed_by"] = "review", e.get("by")
            cur["owner"] = None          # ⭐ 交件即离手：`review` 之后它不再是「谁在跑」
        elif op == "close":
            d = str(e.get("date") or "")
            cur["state"] = f"closed-{d}" + ("#cond" if e.get("cond") else "")
            cur["closed_by"], cur["closed_date"], cur["cond"] = e.get("by"), d, bool(e.get("cond"))
            cur["degraded"] = bool(e.get("degraded"))
            cur["verified"] = bool(e.get("verified", bool(e.get("verdict")) and not e.get("degraded")))
            cur["verdict"] = e.get("verdict")
            cur["owner"] = None
        elif op == "cancel":
            # ⭐ 作废：`closed-<日期>#void`。⛔ 条目**不从 TODO.md 删除**（ID 一旦分配永不复用），
            #    只是从此不可认领；组级终止判据 ③（判决件）对它豁免（见 `progress.py`）。
            d = str(e.get("date") or "")
            cur["state"] = f"closed-{d}#void"
            cur["closed_by"], cur["closed_date"], cur["void"] = e.get("by"), d, True
            cur["cancel_why"] = e.get("why")
            cur["owner"] = None
        elif op == "reopen":
            cur["state"], cur["owner"], cur["reviewed_by"] = "open", None, None
            cur["void"] = False
        elif op == "unblock":
            cur["state"], cur["owner"], cur["blocked_by"] = "open", None, None
        elif op == "block":
            cur["state"] = "blocked-by:" + str(e.get("target") or "?")
            cur["blocked_by"], cur["owner"] = e.get("target"), None
        elif op == "reject":
            cur["n_reject"] += 1
        else:
            cur["n_unknown_op"] += 1          # ⛔ 不认识的 op 单列，不静默当无操作
    return st


def classify(state: str) -> str:
    """态词 → 六个桶之一（`BUCKETS`）。⛔ 不认识的词单列 `unknown`，⛔ 不得静默塞进 `open`。"""
    s = (state or "").strip()
    if s.startswith("closed"):
        return "closed"
    if s.startswith("blocked-by"):
        return "blocked"
    if s.startswith("in-flight"):
        return "in-flight"
    if s == "review":
        return "review"
    if s == "open":
        return "open"
    return "unknown"


def is_void(state: str) -> bool:
    """作废件（`closed-<日期>#void`）。⭐ 归 `closed` 桶，但**豁免判决件**（它没有判决可交）。"""
    return (state or "").startswith("closed") and (state or "").endswith("#void")


# ── 名片 / 存活信标：⭐ 判活只读 fs mtime ──────────────────────────────────────────

#: 名片（`CARD.md`）的栏位 ↔ 内部键。⭐ 名片是**人可读的 `.md`**（`- **键**：值`），
#  ⛔ 但**判活绝不去解析它** —— 存活只看 `stat().st_mtime`（见 `alive_sessions`）。
CARD_FIELDS = (("身份", "session"), ("名字", "name"), ("起始时刻", "started"),
               ("当前认领", "item"), ("代际", "gen"), ("角色", "roles"), ("消费者", "consumer"))
CARD_KEY_BY_LABEL = {label: key for label, key in CARD_FIELDS}
CARD_EMPTY = "——"      # 空值（⛔ 不留空栏：免得下游把「读不到」与「没认领」读成同一个）


def session_dir(coop: Path, sid: str) -> Path:
    """一个会话的文件夹：**名片 ＋ 邮箱同在里面**（一个会话 = 一个文件夹）。"""
    return coop / SESSIONS_DIR / sanitize(sid)


@contextlib.contextmanager
def session_lock(coop: Path, sid: str):
    """按收件会话串行化投递与销毁；锁文件不随会话目录删除。"""
    lock_dir = coop / SESSIONS_DIR / ".locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_dir / f"{sanitize(sid)}.lock"), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def beacon_path(coop: Path, sid: str) -> Path:
    return session_dir(coop, sid) / CARD_NAME


def fmt_card(sid: str, rec: dict) -> str:
    """名片正文（人可读）：标题 ＋ 逐行 `- **键**：值`。"""
    lines = [f"# 会话名片 · {sid}",
             "# ⭐ 判活 = **本件的 fs mtime**（⛔ 不写 hb 值：自报时刻一律不算数；⛔ 判活不解析本件）",
             ""]
    for label, key in CARD_FIELDS:
        v = rec.get(key)
        if key == "roles":
            v = "/".join(v or [])
        lines.append(f"- **{label}**：{v if v not in (None, '') else CARD_EMPTY}")
    return "\n".join(lines) + "\n"


def parse_card(text: str) -> dict:
    """名片正文 → 内部键。⛔ 认不出的行直接跳过（名片烂了也不该让命令崩）。"""
    rec: dict = {}
    for line in text.splitlines():
        m = FIELD_RE.match(line)
        key = CARD_KEY_BY_LABEL.get(m.group("k")) if m else None
        if key is None:
            continue
        v = m.group("v")
        if v == CARD_EMPTY:
            v = ""
        if key == "roles":
            rec[key] = [x for x in v.split("/") if x]
        elif key == "gen":
            rec[key] = int(v) if v.isdigit() else None
        else:
            rec[key] = v or None
    return rec


def beacon_write(coop: Path, sid: str, *, item: str | None = None, gen: int | None = None,
                 name: str | None = None, roles: list[str] | None = None) -> Path:
    """刷新**自己的**名片（temp ＋ `os.replace` ⇒ mtime 就是「上一次心跳」）。

    ⚠️ 名片里的每一栏都**点名它的消费者**（回收器 / 进度条 / 人）；⛔ 没有消费者的字段不许写进来。
    ⚠️ **心跳是原地改值、不是重建名片**：`roles` / `name` / `started` 逐次**沿用旧值**
       （清掉角色等于把该会话的**门禁**悄悄摘了 —— 心跳式的刷新⛔ 不得改身份）。
    """
    p = beacon_path(coop, sid)
    old, _ = beacon_read(coop, sid)
    o = old or {}
    rec = {"session": sid, "name": name or o.get("name") or sid.rsplit("-", 1)[0],
           "item": item, "gen": gen, "started": o.get("started") or utc_iso(),
           "roles": list(o.get("roles") or []) if roles is None else list(roles),
           "consumer": "回收器(coop gc) ＋ 进度条(progress)：存活读数「谁在跑 / 上次心跳 / 当前条目」"}
    atomic_write(p, fmt_card(sid, rec))
    return p


def beacon_read(coop: Path, sid: str) -> tuple[dict | None, float | None]:
    """→ (名片内容, **现读的 fs mtime**)。⛔ 不采信件里任何自报时刻。"""
    p = beacon_path(coop, sid)
    if not p.is_file():
        return None, None
    m = p.stat().st_mtime
    try:
        rec = parse_card(p.read_text(encoding="utf-8"))
    except OSError:
        rec = {}
    return (rec or None), m


def list_beacons(coop: Path) -> list[dict]:
    """→ 会话池（**名片 ＋ 存活信标**；目录序 = 会话序）。

    ⛔ **它不是组织单位**：不派活、不划片、不设席 —— 只有三栏「谁在跑 / 上次心跳 / 当前条目」。
    历史上「按会话分活」失败过两次（席位=职能、分片=编制），根因都是**拿结构承载分工**。
    """
    d = coop / SESSIONS_DIR
    out: list[dict] = []
    if not d.is_dir():
        return out
    for p in sorted(d.glob(f"*/{CARD_NAME}")):
        m = p.stat().st_mtime
        try:
            rec = parse_card(p.read_text(encoding="utf-8"))
        except OSError:
            rec = {}
        out.append({"session": p.parent.name, "path": str(p), "mtime": m,
                    "card": (rec or None), "bad": not rec})
    return out


def alive_sessions(coop: Path, ttl: float, t: float | None = None) -> list[dict]:
    """名片 mtime 落后 ≤ TTL ⇒ 活。⛔ 判据只有 mtime，⛔ 不问「你还在忙吗」。"""
    t = now() if t is None else t
    return [b for b in list_beacons(coop) if t - b["mtime"] <= ttl * 60]


# ── 租约视图 ────────────────────────────────────────────────────────────────────

def lease_view(coop: Path, rec: dict, ttl: float, t: float | None = None) -> dict:
    """一条条目的租约现状。⭐ `hb` = **现读**持有者名片的 fs mtime（⛔ 不是记录里的快照）。

    过期 ⟺ ① 持有者名片**不存在**（会话没了）∨ ② `now - hb > TTL`。

    ⭐ **TTL 取哪个值**：优先**认领/续约那一刻记进日志的 `ttl_min`**（= 条目自己的 `--ttl-min-task`，
    没有才退回全局 `--ttl-min`）。⇒ 租约条款在**认领那一刻冻结**（CAS 语义），⛔ 不被事后改的全局默认回溯改写；
    也正因如此，条目上写的「时限」才有消费者（⛔ 从前它只写进日志、无人读 = 假承诺）。
    """
    t = now() if t is None else t
    eff = rec.get("ttl_min") if rec.get("ttl_min") is not None else ttl
    v = {"held": rec.get("state") == "in-flight" and bool(rec.get("owner")),
         "owner": rec.get("owner"), "gen": rec.get("gen"),
         "hb_snapshot": rec.get("hb_snapshot"), "ttl_min": eff, "expired": False, "why": ""}
    if not v["held"]:
        return v
    p = beacon_path(coop, rec["owner"])
    if not p.is_file():
        v.update(expired=True, hb_file=str(p), hb=None, age_s=None,
                 why=f"持有者 {rec['owner']} 无名片件 ⇒ 判死（⛔ 不看它自述在不在忙）")
        return v
    hb = p.stat().st_mtime
    age = t - hb
    v.update(hb_file=str(p), hb=hb, age_s=age, expired=age > eff * 60,
             why="" if age <= eff * 60 else f"hb 落后 {age:.0f}s > TTL {eff * 60:.0f}s")
    return v


def entry_ttl(rec: dict, ctx_ttl: float) -> float:
    """一条条目的租约 TTL：**条目自己的 `--ttl-min-task` 优先**，没有才退回全局 `--ttl-min`。

    ⭐ 理由：`--ttl-min-task` 是创建时的**必填 6 项之一**，而它从前**零消费者**
    （只写进日志与 `TODO.md` 文本，`gc` 一律按全局默认回收）⇒ 条目上那句
    「时限 N 分钟（超期由 gc 回收）」是**假承诺**。现在认领 / 续约都按它落 `ttl_min`
    ⇒ 租约在**认领那一刻冻结**（CAS），并成为 `lease_view` 判过期的唯一依据。
    """
    v = rec.get("ttl_min_task")
    return float(v) if v is not None else float(ctx_ttl)


def entry_states(coop: Path, group_dir: Path, ttl: float, t: float | None = None) -> dict:
    """→ `{states: {id: 态记录(已附租约视图)}, bad_lines, n_events}`。"""
    t = now() if t is None else t
    events, bad = read_events(group_dir)
    st = fold(events)
    for rec in st.values():
        rec["lease"] = lease_view(coop, rec, ttl, t)
        rec["bucket"] = classify(rec["state"])
    return {"states": st, "bad_lines": bad, "n_events": len(events)}


# ── 条目定义（TODO.md，只追加）────────────────────────────────────────────────────

def parse_todo(path: Path) -> list[dict]:
    """`#### <ID> · 标题` 切条目；取 `**类**` / `**消费者**`，并**告警**遗留的 `**状态**` 行。

    ⚠️ 遗留态行**只报不算** —— v2 起态只认日志；留着它会让人以为改了文件就改了态。
    """
    if not path.is_file():
        return []
    entries: list[dict] = []
    cur: dict | None = None
    for line in path.read_text(encoding="utf-8").splitlines():
        m = ENTRY_RE.match(line)
        if m:
            if cur:
                entries.append(cur)
            cur = {"id": m.group(1), "title": line[m.end():].lstrip(" ·"), "types": [],
                   "consumer": None, "legacy_state": None, "fields": {}}
            continue
        if cur is None:
            continue
        mf = FIELD_RE.match(line)
        if mf:
            k, v = mf.group("k").strip(), mf.group("v").strip().strip("`")
            cur["fields"].setdefault(k, v)
            if k == "状态":
                cur["legacy_state"] = v          # ⚠️ 只报不算：v2 起态只认日志
                continue
        if not cur["types"]:
            mt = TYPE_RE.match(line)
            if mt:
                cur["types"] = [t for t in WORK_TYPES
                                if re.search(rf"(?<![A-Za-z]){t}(?![A-Za-z])", mt.group(1))]
        if cur["consumer"] is None:
            mc = CONSUMER_RE.match(line)
            if mc:
                cur["consumer"] = mc.group(1).strip().strip("`")
    if cur:
        entries.append(cur)
    return entries


# ── 消息：定长头 ＋ 正文（一消息一文件）────────────────────────────────────────────

def fmt_msg(fields: dict, body: str) -> str:
    """序列化一条消息。⚠️ 头栏**逐行 `键: 值`**，值不得含换行 / 空 / 首尾空白。"""
    order = ("from", "to", "sent", "re", "type")
    lines = []
    for k in order:
        v = "" if fields.get(k) is None else str(fields[k])
        if "\n" in v or v != v.strip():
            raise ValueError(f"头栏 {k} 非法（不得含换行或首尾空白）：{v!r}")
        lines.append(f"{k}: {v}")
    return "---\n" + "\n".join(lines) + "\n---\n" + (body.rstrip("\n") + "\n")


def parse_msg(text: str) -> dict:
    """反序列化。⚠️ 只在**第一个** `:` 处切 ⇒ 值里的 `:`（ISO 时刻）不受影响。"""
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        raise ValueError("消息缺头部起始 `---`")
    fields: dict = {}
    i = 1
    while i < len(lines) and lines[i].strip() != "---":
        k, sep, v = lines[i].partition(":")
        if not sep:
            raise ValueError(f"头栏缺 `:`：{lines[i]!r}")
        fields[k.strip()] = v.strip()
        i += 1
    if i >= len(lines):
        raise ValueError("消息缺头部结束 `---`")
    return {"fields": fields, "body": "\n".join(lines[i + 1:])}


def validate_msg(from_: str, to: str, mtype: str, re_: str | None, point: str | None) -> None:
    """发送前的**全部**合法性检查（⭐ 在任何写盘动作**之前**跑 ⇒ 非法消息不会留下半条）。"""
    sanitize(from_)
    sanitize(to)
    if mtype not in MSG_TYPES:
        raise ValueError(f"type 不在闭集内：{mtype!r}（闭集 = {'/'.join(MSG_TYPES)}）")
    if mtype in POINT_REQUIRED and not (point or "").strip():
        raise ValueError(f"type={mtype} 必须带指针 `--point 文件::锚点`（没有位置 = 对方既核不了也否不了）")
    if re_ and not NAME_RE.match(re_.replace(".acked", "")):
        raise ValueError(f"re 非法（应为被回信的文件名主干）：{re_!r}")
    if from_ == to:
        raise ValueError(f"⛔ 不得给自己投信（from == to == {to}）")


def _slice_registry(coop: Path, root: str | None = None):
    from AgentOS.coop.task_slices import SliceRegistry

    if root is not None:
        path = Path(persistence.store_root(root)) / "coop" / "task_slices.json"
    else:
        adjacent = coop / "task_slices.json"
        path = adjacent if adjacent.is_file() else Path(persistence.store_root()) / "coop" / "task_slices.json"
    return SliceRegistry(path)


def _authorize_slice_pair(coop: Path, sender: str, recipient: str,
                          *, root: str | None = None) -> None:
    registry = _slice_registry(coop, root)
    try:
        registry.resolve(sender)
        registry.resolve(recipient)
    except AgentOSError as exc:
        raise PermissionError(
            f"消息端点未绑定可信任务片：{sender!r} -> {recipient!r}"
        ) from exc
    if not registry.allow(sender, recipient):
        raise PermissionError(
            f"拒绝跨任务片或无效消息端点：{sender!r} -> {recipient!r}"
        )


def _authorize_legacy_message(coop: Path, record: dict, recipient: str,
                               *, root: str | None = None) -> None:
    fields = record.get("fields") if isinstance(record, dict) else None
    sender = fields.get("from") if isinstance(fields, dict) else None
    target = fields.get("to") if isinstance(fields, dict) else None
    if target != recipient:
        raise PermissionError("消息接收者与目标信箱不一致")
    _authorize_slice_pair(coop, sender, target, root=root)


def deliver(coop: Path, sender: str, to: str, mtype: str, body: str,
            re_: str | None = None, point: str | None = None,
            *, root: str | None = None) -> Path:
    """投递：写 `sessions/tmp/<唯一名>` → **`os.replace`** 进 `sessions/<to>/inbox/`。

    ⭐ 文件名 = `<UTC压缩>-<发件人>-<序号>.md` ⇒ **定宽前缀 ⇒ 目录序 = 到达序**。
    ⛔ 跨挂载点不原子（同一 coop 树恒为同挂载点）；⛔ 投递后内容不得再改。
    """
    validate_msg(sender, to, mtype, re_, point)
    _authorize_slice_pair(coop, sender, to, root=root)
    with session_lock(coop, to):
        return _deliver_locked(coop, sender, to, mtype, body, re_, point, root=root)


def _deliver_locked(coop: Path, sender: str, to: str, mtype: str, body: str,
                    re_: str | None, point: str | None,
                    *, root: str | None = None) -> Path:
    _authorize_slice_pair(coop, sender, to, root=root)
    inbox = mail_box(coop, to)["inbox"]
    if not beacon_path(coop, to).is_file():
        raise ValueError(f"收件会话不存在或已销毁：{to}")
    tmpd = coop / SESSIONS_DIR / SESSIONS_TMP
    inbox.mkdir(parents=True, exist_ok=True)
    tmpd.mkdir(parents=True, exist_ok=True)
    text = fmt_msg({"from": sender, "to": to, "sent": utc_iso(), "re": re_ or "", "type": mtype},
                   body)
    fd, tpath = tempfile.mkstemp(dir=str(tmpd), prefix="msg-", suffix=".md")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        stamp = stamp_of()
        seq = next_seq(inbox, sender, stamp)
        while (inbox / f"{stamp}-{sender}-{seq:04d}.md").exists():
            seq += 1                        # 同秒同发件人撞名 ⇒ 递增序号（序号就是唯一性令牌）
        final = inbox / f"{stamp}-{sender}-{seq:04d}.md"
        os.chmod(tpath, 0o644)
        os.replace(tpath, final)              # ⭐ 原子入箱：半成品永不出现在 inbox/
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tpath)
        raise
    return final


def next_seq(inbox: Path, sender: str, stamp: str) -> int:
    n = 0
    for f in inbox.glob(f"{stamp}-{sender}-*.md"):
        m = MSG_NAME_RE.match(f.name)
        if m:
            n = max(n, int(m.group("seq")))
    return n + 1


def outbox_append(coop: Path, sid: str, to: str, mtype: str, stem: str) -> None:
    """发件人往**自己的** `outbox.log` 追一行（单写者 append-only）。

    ⭐ 它的存在理由：**收件方的 GC 毁不掉发件历史**（本文件在发件人自己的目录里，写权归本人）。
    """
    append_line(mail_box(coop, sid)["root"] / OUTBOX_NAME,
                "\t".join((stamp_of(), to, mtype, stem, utc_iso())))


def mail_box(coop: Path, sid: str) -> dict[str, Path]:
    """一个会话的邮箱（`sessions/<会话id>/` 里的三格 ＋ `outbox.log`）。"""
    root = session_dir(coop, sid)
    d = {"root": root}
    d.update({k: root / k for k in MAIL_SUBDIRS})
    return d


def mk_session(coop: Path, sid: str) -> dict[str, Path]:
    """起会话时把文件夹**一次建齐**：`CARD.md`（由 `beacon_write` 写）＋ `inbox/` `read/` `overdue/` `outbox.log`。

    ⭐ 五件**从起会话那一刻就在**（⛔ 不靠第一次投递 / 消费时懒建）：一个会话 = 一个文件夹，
    形状固定，才谈得上「销毁 / 备份 / 交接只跑一个地方」。
    """
    b = mail_box(coop, sid)
    for k in MAIL_SUBDIRS:
        b[k].mkdir(parents=True, exist_ok=True)
    ob = b["root"] / OUTBOX_NAME
    if not ob.exists():
        ob.touch()                       # ⛔ 不用 write_text("")：那会**截断**已有发件历史
    return b


#: `sessions/` 下**不是会话**的两个保留位（会话 id 必带 `-短后缀`，撞不上）。
SESSIONS_RESERVED = (SESSIONS_TMP, SESSIONS_ATTIC)


def list_boxes(coop: Path) -> list[str]:
    """现有会话文件夹（`sessions/<会话id>/`，⛔ 不含 `tmp/` 与 `attic/`）。目录序 = 会话序。"""
    d = coop / SESSIONS_DIR
    if not d.is_dir():
        return []
    return sorted(p.name for p in d.iterdir()
                  if p.is_dir() and p.name not in SESSIONS_RESERVED and not p.name.startswith("."))


# ── 会话注销视图（`SESSION.log` 的派生视图）─────────────────────────────────────
#  ⚠️ 与「判活」是**两个正交的维**，⛔ 不得互相冒充：
#    · 判活 = 名片 fs mtime（不变量 ③，只取自 fs，⛔ 不收自述）；
#    · 注销 = `SESSION.log` 里的事件流（本人 `session-end` 自述「我不再跑了」）。
#  ⭐ 注销**只作用于会话文件夹的自清理与读数**，⛔ **不作用于租约判活** ——
#    否则「注销」会变成一把秒杀别人租约的刀，绕过 §4「回收必须留痕」。

def read_session_events(coop: Path) -> tuple[list[dict], int]:
    """读 `<coop>/SESSION.log`（JSONL）→ (事件列表[**行序**], 坏行数)。⛔ 不按 `at` 重排。"""
    f = coop / "SESSION.log"
    if not f.is_file():
        return [], 0
    events: list[dict] = []
    bad = 0
    for raw in f.read_text(encoding="utf-8").splitlines():
        if not raw.strip():
            continue
        try:
            o = json.loads(raw)
        except json.JSONDecodeError:
            bad += 1
            continue
        if isinstance(o, dict) and (o.get("by") or o.get("session")):
            events.append(o)
        else:
            bad += 1
    return events, bad


def ended_sessions(coop: Path) -> set[str]:
    """已注销的会话 id 集合：**按行序**取每个 id 的最后一个事件，是 `session-end` 即已注销。

    ⭐ 「行序即因果序」的同一把尺：⛔ 不按 `at` 排序（时钟偏差不当因果）。
    ⇒ 注销之后又 `session-new` / `beacon` 复活 ⇒ 最后一个事件不是 `session-end` ⇒ 立刻回到未注销。
    """
    last: dict[str, str] = {}
    for e in read_session_events(coop)[0]:
        sid = e.get("by") or e.get("session")
        op = e.get("op")
        if op == "session-end":
            last[sid] = "session-end"
        elif op in ("session-new", "beacon"):
            last.pop(sid, None)
    return {s for s, v in last.items() if v == "session-end"}


def is_ended(coop: Path, sid: str) -> bool:
    """该会话是否已注销（⛔ 与「活不活」无关；见上面两维互不冒充的说明）。"""
    return sid in ended_sessions(coop)


def mail_count(coop: Path, sid: str) -> dict[str, int]:
    """一个信箱的三格计数（`inbox` 未读 / `read` 已消费 / `overdue` 超期未读）。

    ⚠️ 三格**各自数各自目录**，⛔ 不相减、⛔ 不合并成一个「积压」数（三个数各有各的消费者）。
    """
    b = mail_box(coop, sid)
    return {k: (len(list(b[k].glob("*.md"))) if b[k].is_dir() else 0) for k in MAIL_SUBDIRS}


def assert_owner(sid: str, by: str, what: str) -> None:
    """⭐ 写权：**只有本人能动自身 `read/` / `overdue/` / `outbox.log` / 名片**（别人只许写你的 `inbox/`）。"""
    if sid != by:
        raise PermissionError(f"⛔ 拒绝：{by} 试图动 {sid} 的 {what}（只有本人能动它；别人只能投它的 inbox/）")


def _pending_paths(coop: Path, sid: str) -> list[Path]:
    """仅供已鉴权消费与 GC 保存历史件使用；不是会话读取入口。"""
    d = mail_box(coop, sid)["inbox"]
    return sorted(d.glob("*.md")) if d.is_dir() else []


def mail_pending(coop: Path, sid: str, *, requester: str | None = None,
                 root: str | None = None) -> list[Path]:
    """只返回已鉴权同片的未读信；缺失身份不作为维护权限。"""
    if requester is None:
        raise PermissionError("读取邮箱必须提供可信请求者身份")
    registry = _slice_registry(coop, root)
    target = registry.resolve(sid)
    caller = registry.resolve(requester)
    if target["task_slice_id"] != caller["task_slice_id"]:
        raise PermissionError("拒绝跨任务片读取邮箱")
    visible: list[Path] = []
    for path in _pending_paths(coop, sid):
        try:
            _authorize_legacy_message(
                coop, parse_msg(path.read_text(encoding="utf-8")), sid, root=root
            )
        except (OSError, ValueError, PermissionError, AgentOSError):
            continue
        visible.append(path)
    return visible


def drain(coop: Path, sid: str, by: str, *, root: str | None = None) -> list[dict]:
    """消费可信消息：`inbox/*` → **rename 进自己的** `read/`。"""
    assert_owner(sid, by, "read/")
    _slice_registry(coop, root).resolve(by)
    box = mail_box(coop, sid)
    box["read"].mkdir(parents=True, exist_ok=True)
    got: list[dict] = []
    for f in _pending_paths(coop, sid):
        try:
            rec = parse_msg(f.read_text(encoding="utf-8"))
            _authorize_legacy_message(coop, rec, sid, root=root)
        except (ValueError, OSError, PermissionError, AgentOSError):
            # Unknown, forged, cross-slice, and malformed history remains in inbox.
            continue
        rec["stem"] = f.name[:-3]
        rec["path"] = str(f)
        got.append(rec)
        os.replace(f, box["read"] / f.name)
    return got


def ack(coop: Path, sid: str, by: str, stem: str, *, no_reply: bool = False,
        note: str = "", point: str | None = None,
        root: str | None = None) -> Path | None:
    """回执：把该信在该会话的 `read/` 里标成 `.acked.md`（⭐ **改名不动内容**），并**可选**回一条 `answer`。

    ⛔ 回执**不是**「已收到」的礼貌 —— 它必须带一条对方还不知道的读数（否则不回）。
    """
    assert_owner(sid, by, "read/")
    _slice_registry(coop, root).resolve(by)
    box = mail_box(coop, sid)
    cands = list(box["read"].glob(f"{stem}.md")) + list(box["read"].glob(f"{stem}.acked.md"))
    src = cands[0] if cands else None
    if src is None:
        raise FileNotFoundError(f"⛔ {sid} 的 read/ 里没有 {stem}（回执只对**已消费**的信做）")
    rec = parse_msg(src.read_text(encoding="utf-8"))
    _authorize_legacy_message(coop, rec, sid, root=root)
    sent: Path | None = None
    if not no_reply:
        to = rec["fields"].get("from", "")
        sent = deliver(coop, sid, to, "answer", note or f"ack {stem}", re_=stem,
                       point=point, root=root)
        outbox_append(coop, sid, to, "answer", sent.name[:-3])
    if src.name.endswith(".acked.md"):
        return sent
    os.replace(src, box["read"] / f"{stem}.acked.md")   # ⭐ 前缀保持 ⇒ 到达序不破
    return sent
