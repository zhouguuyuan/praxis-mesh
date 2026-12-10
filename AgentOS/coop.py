#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""coop · 协作协议 v2 的动作入口（工具中立 · 只用标准库）。

    python3 tools/coop.py <动作> [选项]         # ⛔ 所有状态变更**只经本工具**，不手改文件

动作一览（认领 / 续约 / 释放 / 回收 ＋ 任务创建 ＋ 邮箱 ＋ GC ＋ 体检）：

    session-new  起一个会话（生成 `名字-短随机后缀` 的 id ＋ 名片，声明角色）
    beacon       心跳：刷新自己的名片 mtime（⭐ 判活只认 fs mtime，⛔ 不认自述）
    new          创建轻量任务（仅 ID 与目标必填）
    claim        认领 = 取得租约（gen 递增；并发认领按组串行裁定）
    renew        续约（刷自己的名片）
    release      主动释放 ⇒ 条目回到 open
    reclaim      回收过期租约（append 一行日志 ＋ gen 递增）
    review       转 `review`（builder 的牙齿：无验证命令 ⇒ 拒）
    close        转 `closed`（可直接未验证收口；提交判决件时核负控，进度明确区分）
    reopen / block
    send / drain / peek / ack            邮箱四动作（一消息一文件）
    status       现读一切（态 / 租约 / 会话池 / 邮箱积压）
    gc           机械回收（默认 dry-run；判据只有 fs mtime 与目录计数）
    doctor       体检（白名单外的件 / 无消费者的件 / 遗留态行 / 弱会话名 / 根指令文件预算）

⭐ 三条不变量（与 `cooplib.py` 同源）：态只认 `LEASE.log`；判据 = 日志行序；时刻只取自 fs mtime。

⭐ **组级读-改-追加一律按 `<组>/LEASE.log` 的 flock 串行**（`group_lock`）：claim / reclaim /
renew / release / review / close / reopen / block / unblock / cancel / new 全部经 `@locked_group`，
`gc` 的 reclaim 与 `archive` 的搬移也在锁内重判。⛔ 只给 claim/reclaim 加锁是**漏的**：
`close` 与 `cancel` 并发时，一方读到 `open`、另一方随后作废，合出来的账自相矛盾。
"""

from __future__ import annotations

import argparse
import calendar
import contextlib
import fcntl
import functools
import hashlib
import json
import math
import os
import re
import shutil
import sys
import time
from pathlib import Path

# 直接脚本入口与 python -m 使用同一项目包，不能依赖调用方的 PYTHONPATH。
if __package__ in (None, ""):
    # 源码宿主的 AgentOS 在仓根，wheel/ editable 安装则在脚本父目录的上一级；
    # 两种形态都不能依赖当前工作目录或调用方的 PYTHONPATH。
    _entry = Path(__file__).resolve()
    _package_parent = _entry.parent.parent
    _source_root = _entry.parents[2]
    _import_root = _package_parent if (_package_parent / "AgentOS").is_dir() else _source_root
    sys.path.insert(0, str(_import_root))
from AgentOS.core import persistence
from AgentOS.core.errors import AgentOSError

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cooplib as C  # noqa: E402

# ── 角色标签（仅作会话名片描述，不参与动作授权） ────────────────────────────────
ROLES = ("orchestrator", "architect", "builder", "verifier", "registrar")
DEFAULT_ROLES = ("orchestrator", "builder", "verifier")
SELFREPORT_RE = re.compile(r"已验证|已通过|应该是|大概|OK|通过$")
#: 取判决件里那行负控读数 ⇒ 落进 `close` 的 `negctl` 字段。
#: ⚠️ 三条**缺一条就退回「捕到别的行」**，故必须同时成立：
#:   ① `[^\n]*?` **非贪婪**：本仓标准跑法含 `-p no:randomly`、锚点写法含 `pkg::sym`
#:      ⇒ 贪婪会把冒号吃到行内**最后一个**，落库的 `negctl` 变成那之后的尾巴（实测：
#:      `'randomly` ⇒ 0（…）'`）。
#:   ② 锚在**列表项形态**（`^[ \t]*-\s+`）：`search` 取的是**全文第一条**匹配，不锚行首
#:      就等于认「任意含 `负控` ＋冒号」的行 ⇒ 声明行 `- **负控插件**：…` 与散文提及都会
#:      顶替判据行（2026-09-28 现读：19 件真判决件里 **5 件**落库的是别的行；更坏的是
#:      **只有声明行**时 `close` 照样放行 —— 该门禁判存在不判内容）。
#:   ③ 标记体只收 `**负控**` / `**负控（…）**`（协议体例 ＋ 自造写法两种）：`负控插件`
#:      这类**声明**不是读数，⛔ 不得充当判据。
#: ⛔ 别再加「必须含 `⇒`」：实测 `coop/governance-carriers/VERDICT-governance-carriers-001.md`
#:    的负控行不带箭头，加了会误拒合法件。负控见 `selftest.py::负控⑪` / `⑫`。# 举证行必须是**判据行**：`- **负控**：<命令 ⇒ 读数>`（声明行 `- **负控插件**：…` 不算）。
# 括号可在加粗内外两侧；⛔ 标签必须就是「负控」，否则 `**负控插件**` 会冒充判据行。
VERDICT_NEG_RE = re.compile(
    r"^[ \t]*-\s+\*\*负控(?:\*\*（[^\n]*?）|（[^\n]*?）\*\*|\*\*)[：:]\s*(\S.*)", re.M)


class Ctx:
    def __init__(self, args) -> None:
        self.root = Path(args.root).resolve()
        coop = C.resolve_coop(self.root)
        if coop is None:
            die(f"⛔ 找不到 coop 目录（`{self.root}/coop` 或直接给 coop 目录本身）", 2)
        self.coop: Path = coop
        self.ttl = C.ttl_min(getattr(args, "ttl_min", None))
        self.json = bool(getattr(args, "json", False))
        self.checkpoint_ttl_days = getattr(args, "checkpoint_ttl_days", C.DEFAULT_CHECKPOINT_TTL_DAYS)

    def group(self, name: str, *, write: bool = False) -> Path:
        """组名 → 组目录。⭐ **唯一的解析口**：活区与归档区都认（⛔ 从前是硬拼 `coop/<名>`
        ⇒ 组一进归档区，所有按名解析的命令都会报「无此组」—— 一个**假原因**）。

        ⛔ `write=True` 的调用点一律拒**归档组**：归档区是**终局坟墓**，⛔ 不许再往里加条目 /
        翻租约（否则坟里会长出新的活，而进度条按位置把它读成「已归档」）。读路径（`status` /
        `progress` / `doctor` / `gc`）**不设这道门** —— 归档组的读数必须照常现算。
        """
        C.sanitize(name)
        g = next((p for p in C.list_groups(self.coop) if p.name == name), None)
        if g is None:
            die(f"⛔ 无此组：{name}（现有：{', '.join(p.name for p in C.list_groups(self.coop)) or '（无）'}）", 2)
        if write and C.is_archived(g):
            die(f"⛔ 组 `{name}` **已归档**（`{g.relative_to(self.coop)}`）⇒ 它已终局，"
                f"⛔ 不许再往里加条目 / 翻租约。接着干请重建一个组（`group-new`）；"
                f"归档只读（索引 = `{C.ARCHIVE_DIR}/{C.ARCHIVE_INDEX}`）", 4)
        return g


def die(msg: str, code: int = 1) -> None:
    print(msg, file=sys.stderr)
    sys.exit(code)


def out(ctx: Ctx, human: str, payload: dict | None = None) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
          if ctx.json and payload is not None else human)


# ── 会话 / 名片 ─────────────────────────────────────────────────────────────────

@contextlib.contextmanager
def group_lock(gdir: Path):
    """组的**读-改-追加**必须串行：日志行序是唯一真相，交错追加会让 fold 读到矛盾的中间态。

    覆盖全部组级写动作（不只 claim/reclaim）——`close` 与 `cancel` 并发时，
    一方读到的 `open` 会被另一方的追加作废，回收的租约与刚写的行合成一条自相矛盾的账。
    """
    try:
        fd = os.open(str(gdir / C.LOG_NAME), os.O_RDWR | os.O_CREAT, 0o644)
    except FileNotFoundError:
        # 组在「解析组名」⇢ 「加锁」之间被 `archive` 搬走 ⇒ 不是崩溃，是一个要说清楚的原因。
        die(f"⛔ 组目录已不在原位（可能刚被并发者 `archive` 搬走）：{gdir}"
            f" ⇒ 重新 `list` / `status` 看现态，⛔ 不要按旧路径重试", 2)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def locked_group(fn):
    """把所有**组级写动作**套进同一把组锁（⛔ 只给 claim/reclaim 加锁是漏的）。"""
    @functools.wraps(fn)
    def wrapper(ctx: Ctx, a) -> int:
        gdir = ctx.group(a.group, write=True)
        with group_lock(gdir):
            return fn(ctx, a)
    return wrapper


def gate(ctx: Ctx, sid: str, _kind: str) -> None:
    """写动作只校验会话名片与注销状态；角色标签不参与授权。"""
    if C.is_ended(ctx.coop, sid):
        die(f"⛔ {sid} **已注销**（`SESSION.log` 里最后一次事件是 `session-end`）⇒ 它的写动作一律拒收。"
            f"复活只有一条路：`session-new --name … --sid {sid}` 重新登记。", 6)
    card, _ = C.beacon_read(ctx.coop, sid)
    if not card:
        die(f"⛔ {sid} 没有名片 ⇒ 先跑 `session-new --name <名> [--roles …]`", 6)


def log(ctx: Ctx, gdir: Path, **rec) -> None:
    rec.setdefault("v", C.SCHEMA)
    rec.setdefault("at", C.now())
    C.append_line(gdir / C.LOG_NAME, json.dumps(rec, ensure_ascii=False, sort_keys=True))


def slog(ctx: Ctx, **rec) -> None:
    """会话级事件日志（`<coop>/SESSION.log`）：会话池的历史留痕，⛔ 与会话文件夹的销毁解耦。"""
    rec.setdefault("v", C.SCHEMA)
    rec.setdefault("at", C.now())
    C.append_line(ctx.coop / "SESSION.log", json.dumps(rec, ensure_ascii=False, sort_keys=True))


def load(ctx: Ctx, gdir: Path) -> dict:
    es = C.parse_todo(gdir / "TODO.md")
    st = C.entry_states(ctx.coop, gdir, ctx.ttl)
    return {"entries": es, "by_id": {e["id"]: e for e in es}, **st}


def refuse(ctx: Ctx, gdir: Path, eid: str, sid: str, want: str, why: str, code: int = 3) -> int:
    """拒收**必须留痕**（追加一行 `reject`）—— ⛔ 静默拒绝等于没拒绝。"""
    log(ctx, gdir, op="reject", id=eid, by=sid, want=want, why=why)
    print(f"⛔ 拒绝 {want}（by {sid} · {eid}）：{why}", file=sys.stderr)
    return code


def dep_lookup(ctx: Ctx, gdir: Path, dep: str) -> tuple[Path | None, dict | None]:
    """读**前置** `dep` 的所在组与现态 → `(组目录 | None, 态记录 | None)`。

    ⭐ **`new` 与 `claim` 共用本函数**（⛔ 同一个量算两遍，守卫只改一处时另一处就静默失真）：
    从前 `new` 把**全仓**的 ID 都算「存在」、而 `claim` 只在**本组**查表 ⇒ 一条跨组前置
    建的时候被照单全收、领的时候**永远报「不存在」**（既是假原因，又让那条**认领不了**）。
    本组优先；本组没有才去别的组找 —— **只为把「跨组」与「不存在」分开报**（判据见 §3）。
    """
    d = load(ctx, gdir)
    if dep in d["by_id"]:
        return gdir, d["states"].get(dep) or C._blank(dep)
    for other in C.list_groups(ctx.coop):
        if other.name == gdir.name:
            continue
        if dep in {e["id"] for e in C.parse_todo(other / "TODO.md")}:
            st = C.fold(C.read_events(other)[0])
            return other, st.get(dep) or C._blank(dep)
    return None, None


def need_entry(ctx: Ctx, gdir: Path, eid: str) -> dict:
    d = load(ctx, gdir)
    if eid not in d["by_id"]:
        die(f"⛔ 条目 {eid} 不在 {gdir.name}/TODO.md（⛔ ID 不得即兴编号；先 `new` 或核对 ID）", 2)
    rec = d["states"].get(eid) or C._blank(eid)
    return {"entry": d["by_id"][eid], "rec": rec, "lease": rec.get("lease")
            or C.lease_view(ctx.coop, rec, ctx.ttl)}


# ── 动作 ───────────────────────────────────────────────────────────────────────

def a_group_new(ctx: Ctx, a) -> int:
    """按需建**一个**组 —— ⭐ 组由活产生。

    ⛔ **一次只建一个**是**结构性**约束：专挡「一次预置一张阶段/职能清单」——
    那等于把分工写进结构（§12.2，失败过两次）。空组由 `doctor` 报出。
    """
    gate(ctx, a.by, "new")
    name = (a.name or "").strip()
    try:
        C.sanitize(name)
    except ValueError as exc:
        die(f"⛔ {exc}", 2)
    if name in C.GROUPS_RESERVED:
        die(f"⛔ `{name}` 是保留名（顶层归档区）⇒ 换一个组名", 2)
    # ⭐ 重号判据要**同时**看活区与归档区：组名是 ID 命名空间的一部分（`<组名>-<序号>`）⇒
    #    允许与归档组同名 = 两个目录同名 ⇒ `progress.py` 按组名收表会**静默互相覆盖**（§12.24）。
    if any(p.name == name for p in C.list_groups(ctx.coop)) or (ctx.coop / name).exists():
        die(f"⛔ 组已存在：{name}"
            f"（现有：{', '.join(p.name for p in C.list_groups(ctx.coop)) or '（无）'}）", 2)
    # 复用 `coop_init.py` 的三个骨架模板（⛔ 不复用它 `planned()`：那会连整套骨架一起算进来）
    import coop_init
    for fn, tpl in (("GOAL.md", coop_init.GOAL_TPL),
                    ("TODO.md", coop_init.TODO_TPL),
                    ("WORKLOG.md", coop_init.WORKLOG_TPL)):
        C.atomic_write(ctx.coop / name / fn, tpl.format(g=name))
    slog(ctx, op="group-new", group=name, by=a.by)
    sw = archive_hint(ctx, a)      # ⭐ 建组这一刻报一次堆积累读数（§9.6；⚠️ 只读、⛔ 不动盘）
    out(ctx, f"✅ 建组 `{name}`：{name}/{{GOAL,TODO,WORKLOG}}.md\n"
             f"   ⭐ 组由活产生 ⇒ 紧接着 `coop.py new --group {name} …` 落第一条条目；"
             f"⛔ 空组会被 `doctor` 报成「编制残骸」。\n{sw['human']}",
        {"group": name, "by": a.by, "archive": sw["data"]})
    return 0


def a_session_new(ctx: Ctx, a) -> int:
    sid = a.sid or C.new_session_id(a.name)
    C.sanitize(sid)
    roles = [r.strip() for r in (a.roles or ",".join(DEFAULT_ROLES)).split(",") if r.strip()]
    bad = [r for r in roles if r not in ROLES]
    if bad:
        die(f"⛔ 角色不在闭集内：{bad}（闭集 = {'/'.join(ROLES)}；⛔ 不许再细分）", 2)
    C.mk_session(ctx.coop, sid)
    p = C.beacon_write(ctx.coop, sid, name=a.name, item=None, gen=None, roles=roles)
    slog(ctx, op="session-new", by=sid, roles=roles)
    out(ctx, f"会话 = {sid}\n角色 = {'/'.join(roles)}（仅名片描述）\n名片 = {p}",
        {"session": sid, "roles": roles, "card": str(p)})
    return 0


def a_session_end(ctx: Ctx, a) -> int:
    """会话**显式注销**（本人主动说「我不再跑了」）。⛔ 它**不删文件夹**（销毁是 `gc` 的活，且要空箱）。

    两条牙齿（fail-closed，⛔ 无 `--force`，因为那会把「回收必须留痕」旁路掉）：

      ① **只有本人能注销自己**（写权：⛔ 别人动不了你的名片 / 邮箱 / 注销标记）；
      ② **不得带着在途租约注销** —— 否则就是拿注销当刀，秒杀自己的租约而不留 `reclaim` 痕。
         先 `release`（退回）或让别人 `reclaim`（过期后）。

    ⭐ 注销之后的边界：该会话的一切**写动作一律拒收**（见 `gate`）；复活唯一路径 = 重新
    `session-new --sid <同一个>`（会往 `SESSION.log` 落一行 `session-new`，注销标记自动撤销）。
    ⇒ 「注销」因此是**行序可折的派生视图**，与「判活」（只看名片 fs mtime）是**两个正交的维**。
    """
    sid = a.by
    if a.session and a.session != sid:
        die(f"⛔ 只有本人能注销自己：{sid} 试图注销 {a.session}"
            f"（写权按目录分：⛔ 别人动不了你的名片 / 邮箱 / 注销标记）", 6)
    holders = []
    for gdir in C.list_groups(ctx.coop):
        d = load(ctx, gdir)
        holders += [f"{gdir.name}/{eid}" for eid, r in d["states"].items()
                    if r.get("owner") == sid and r["state"] == "in-flight"]
    if holders:
        die(f"⛔ {sid} 仍持有在途租约：{', '.join(holders)}\n"
            f"   ⇒ 注销不得带走租约（那样回收就不留痕了）。先 `release` 退回，"
            f"或等它过期后由别人 `reclaim`。", 4)
    if C.is_ended(ctx.coop, sid):
        out(ctx, f"（{sid} 此前已注销；本次再落一行 `session-end`，无副作用）", {"session": sid})
    slog(ctx, op="session-end", by=sid, why=a.why or "")
    out(ctx, f"✅ 已注销会话 {sid}（`SESSION.log` 已留痕）\n"
             f"   ⭐ 该会话后续写动作一律拒收；复活 = `session-new --name … --sid {sid}`\n"
             f"   ⭐ 文件夹由 `gc` 在**三格皆空**时销毁（⛔ 未读信绝不随文件夹消失）",
        {"session": sid, "ended": True})
    return 0


def a_beacon(ctx: Ctx, a) -> int:
    if C.is_ended(ctx.coop, a.by):
        die(f"⛔ {a.by} 已注销 ⇒ 不再收心跳。复活唯一路径："
            f"`session-new --name … --sid {a.by}`（⛔ 不许靠刷新名片把注销抹掉）", 6)
    C.beacon_write(ctx.coop, a.by, item=a.item, gen=a.gen)
    card, m = C.beacon_read(ctx.coop, a.by)
    out(ctx, f"心跳刷新：{a.by}　mtime = {m:.6f}（⭐ 判活只读这个 mtime）",
        {"session": a.by, "hb": m, "card": card})
    return 0


@locked_group
def a_new(ctx: Ctx, a) -> int:
    """创建轻量任务；仅 ID 与目标必填，协作细节按需登记。"""
    gdir = ctx.group(a.group, write=True)
    gate(ctx, a.by, "new")
    miss, rej = [], []
    goal = (a.goal or "").strip()
    cmds = [c.strip() for c in (a.cmd or []) if c.strip()]
    expect = (a.expect or "").strip()
    boundary = (a.boundary or "").strip()
    consumer = (a.consumer or "").strip()
    dep = (a.dep or "").strip()
    doc = (getattr(a, "doc", None) or "").strip()
    if not goal or "\n" in goal:
        miss.append("目标（单行）")
    # 可选字段有值时才校验其结构；文档先行是开发规范，不是 coop 建单门槛。
    if doc:
        doc_path, sep, doc_anchor = doc.partition("::")
        if not sep or not doc_path or not doc_anchor:
            rej.append(f"文档锚点形态非法：{doc!r}（须 `<路径>::<锚点>`）")
        elif not any((base / doc_path).exists() for base in (ctx.root, ctx.coop.parent)):
            rej.append(f"文档锚点指向的件不在盘上：`{doc_path}`")
    if any(SELFREPORT_RE.search(c) for c in cmds):
        rej.append("验证命令是自报式描述（需可复跑命令）")
    if a.redline:
        rej.append("触碰红线（花钱 / 上线 / 改红线本体）⇒ **留给人**，⛔ 机器不得自动创建")
    if not C.NAME_RE.match(a.id or ""):
        rej.append(f"ID 形态非法：{a.id!r}（须 `[A-Za-z0-9][A-Za-z0-9._-]{{0,63}}`）—— "
                   f"⛔ 它会进文件名 `VERDICT-<ID>.md` ⇒ 不许带 `/` 或 `..`")
    d = load(ctx, gdir)
    if a.id in d["by_id"]:
        rej.append(f"ID 已存在：{a.id}（⛔ 登记 ID 不得重用）⇒ 换一个 ID")
    if dep and dep.lower() != "none":
        # ⭐ 依赖的存在性在此 fail-closed：⛔ 从前只判「非空」⇒ 一个**拼错的依赖 ID** 会被
        #    照单全收，然后在 `claim` 时才报「不存在」—— 那条目从此**永远不可认领**，
        #    而建它的人早已收工。边界要建的时候界定，不要留到认领时。
        g2, _ = dep_lookup(ctx, gdir, dep)
        if dep == a.id:
            rej.append(f"依赖自环：{a.id} 依赖它自己 ⇒ 它永远等不到自己收口")
        elif g2 is None:
            rej.append(f"依赖不存在：`{dep}`（⛔ 拼错的依赖会让这条**永远不可认领**）"
                       f"⇒ 先搜再建；确实无前置就填 `none`")
        elif g2 != gdir:
            rej.append(f"⛔ 依赖**跨组**：`{dep}` 在组 `{g2.name}` —— `--dep` 只认**本组**"
                       f"（「有前置不得并行」是本组清单内的调度约束）；跨组排序走 `handoff` 消息（§7）"
                       f"。⛔ 从前这里收下它、`claim` 却在别处找不到它 ⇒ 那条**永远认领不了**且原因是假的")
    if miss or rej:
        print(f"⛔ 拒绝创建 {a.id}：")
        for m in miss:
            print(f"   · 缺 {m}")
        for r in rej:
            print(f"   · {r}")
        return 2
    block = [f"\n#### {a.id} · {a.title or goal}", f"- **目标**：{goal}"]
    if cmds:
        block.append(f"- **判据**：{'；'.join(f'`{c}`' for c in cmds)}"
                     + (f" ⇒ 期望读数 `{expect}`" if expect else ""))
    elif expect:
        block.append(f"- **期望读数**：{expect}")
    if boundary:
        block.append(f"- **边界**：⛔ {boundary}")
    if consumer:
        block.append(f"- **消费者**：{consumer}")
    if dep:
        block.append(f"- **依赖**：{dep}")
    if a.ttl_min_task is not None:
        block.append(f"- **时限**：{a.ttl_min_task} 分钟（TTL；超期由 `gc` 回收）")
    block.append(f"- **类**：`{a.type}`")
    if doc:
        block.append(f"- **文档锚点**：`{doc}`")
    if a.rollback:
        block.append(f"- **回滚点**：{a.rollback}")
    C.append_line(gdir / "TODO.md", "\n".join(block) + "\n")
    log(ctx, gdir, op="new", id=a.id, by=a.by, goal=goal, consumer=consumer or None,
        dep=dep or None, ttl_min_task=a.ttl_min_task, cmd=cmds or None,
        expect=expect or None, doc=doc or None)
    out(ctx, f"✅ 已创建 {a.id}（态 = open；可选 `claim` 进行并发协调）",
        {"id": a.id, "dep": dep or None, "consumer": consumer or None})
    return 0


@locked_group
def a_claim(ctx: Ctx, a) -> int:
    """`@locked_group` 已按组日志锁串行化状态检查与追加，避免两个并发认领者双重获租。"""
    return _a_claim_locked(ctx, a)


def _a_claim_locked(ctx: Ctx, a) -> int:
    gdir = ctx.group(a.group, write=True)
    gate(ctx, a.by, "claim")
    x = need_entry(ctx, gdir, a.id)
    rec, lease = x["rec"], x["lease"]
    dep = (x["entry"].get("fields", {}).get("依赖") or "none").strip()
    dep_warn = ""
    if dep and dep.lower() != "none":
        g2, ds = dep_lookup(ctx, gdir, dep)     # ⭐ 与 `new` 同一段代码（⛔ 别在别处再查一遍）
        where = "" if g2 is None or g2 == gdir else f"（它在组 `{g2.name}`）"
        if ds is None:
            return refuse(ctx, gdir, a.id, a.by, "claim",
                          f"⛔ 前置依赖 `{dep}` **全仓查不到**{where} ⇒ 先 `new` 补一条，或核对拼写", 4)
        if C.classify(ds["state"]) != "closed":
            return refuse(ctx, gdir, a.id, a.by, "claim",
                          f"⛔ 有前置依赖 {dep}{where}（现有态 = {ds['state']}）"
                          f"⇒ 有前置**不得并行**，先等它 closed", 4)
        if ds.get("void"):
            # ⭐ §6 把作废计为「收口」⇒ 它**放行**；但作废的意思是「这条不该存在」，前提**从未交付**。
            #    ⛔ 静默放行 = 把「没做」印成「做完了」⇒ 在放行的那一刻把这件事说出来。
            dep_warn = (f"　⚠️ 前置 {dep} 是**作废件**（`{ds['state']}`）⇒ 它的前提**从未交付**；"
                        f"§6 把作废计为收口、故不挡认领，⛔ 但它不等于做完了")
    b0 = C.classify(rec["state"])
    if b0 in ("closed", "review"):
        # ⭐ `4` = 状态前置（⛔ 不是 `3` 的代际/CAS）：态不对，改 `gen` 也认领不了。
        return refuse(ctx, gdir, a.id, a.by, "claim",
                      f"态是 `{rec['state']}` ⇒ 先 `reopen`（⛔ 不许在 review/closed 上叠认领）", 4)
    if b0 == "blocked":
        # ⭐ `block` 的牙齿：⛔ 从前这里**不拒** blocked ⇒ 任何人 claim 一下就把阻塞**静默穿过去**，
        #    而持有者本人却被 `_owner_ok` 挡在 renew/release 之外 ⇒ 既挡不住别人、自己又解不开。
        return refuse(ctx, gdir, a.id, a.by, "claim",
                      f"态是 `{rec['state']}`（阻塞未解）⇒ 先 `unblock` 解阻塞，"
                      f"或由别人 `unblock` 退回 ⇒ ⛔ block 不是装饰，它挡认领", 4)
    if a.gen is not None and int(a.gen) != rec["gen"]:
        return refuse(ctx, gdir, a.id, a.by, "claim",
                      f"代际号不符：持有 {a.gen} ≠ 现读 {rec['gen']}（CAS 失败）")
    if lease["held"] and not lease["expired"]:
        return refuse(ctx, gdir, a.id, a.by, "claim",
                      f"已被 {lease['owner']} 持有（gen {rec['gen']}，{lease['why'] or 'hb 未过期'}）"
                      f"⇒ 本人只应有一条 in-flight；⛔ 未过期不得抢", 4)
    if lease["held"] and lease["expired"]:
        return refuse(ctx, gdir, a.id, a.by, "claim",
                      f"租约**已过期**（{lease['why']}）⇒ 先 `reclaim --id {a.id} --by {a.by}`"
                      f"（或加 `--take` 一步到位）—— ⭐ 回收必须**留痕**（追加日志 ＋ gen 递增），"
                      f"⛔ 不许静默顶替")
    states = load(ctx, gdir)["states"]
    mine = [i for i, r in states.items() if r.get("owner") == a.by and r["state"] == "in-flight"]
    if len(mine) >= a.max_per_session:
        return refuse(ctx, gdir, a.id, a.by, "claim",
                      f"在途件数封顶：{a.by} 已持 {len(mine)} 条（上限 {a.max_per_session}）", 4)
    inflight = [i for i, r in states.items() if r["state"] == "in-flight"]
    if len(inflight) >= a.max_inflight:
        return refuse(ctx, gdir, a.id, a.by, "claim",
                      f"在途件数封顶：本组已 {len(inflight)} 条（上限 {a.max_inflight}）", 4)
    eff = C.entry_ttl(rec, ctx.ttl)
    C.beacon_write(ctx.coop, a.by, item=a.id, gen=rec["gen"] + 1)
    log(ctx, gdir, op="claim", id=a.id, by=a.by, gen=rec["gen"] + 1, ttl_min=eff,
        hb=C.beacon_path(ctx.coop, a.by).stat().st_mtime)
    out(ctx, f"✅ 认领 {a.id}：{a.by}　gen = {rec['gen'] + 1}　TTL = {eff:g} 分钟"
             f"（⭐ 取条目自己的时限；⛔ 不被全局默认回溯改写）\n"
             f"   续约 `coop.py renew --group {gdir.name} --id {a.id} --by {a.by} --gen {rec['gen'] + 1}`"
             + dep_warn,
        {"id": a.id, "by": a.by, "gen": rec["gen"] + 1, "ttl_min": eff,
         "dep_void_warn": dep_warn.strip() or None})
    return 0


def _owner_ok(ctx: Ctx, gdir: Path, a, x: dict, op: str) -> int | None:
    rec = x["rec"]
    # ⭐ **顺序 = 诊断特异性**：代际号不符是**最具体**的成因（僵尸拿旧 `gen` 回来写），先判它 ⇒ `3`。
    #    ⛔ 若先判态，被回收后的条目态是 `open`，僵尸会拿到「态不是 in-flight」（`4`）—— 那是**对但没用**
    #    的诊断（他真正的问题是租约没了、不是态变了），而 `3` 才是调用方该去查 `gen` 的信号。
    if a.gen is not None and int(a.gen) != rec["gen"]:
        return refuse(ctx, gdir, a.id, a.by, op,
                      f"⛔ 代际号过旧：{a.gen} ≠ 现读 {rec['gen']}（被回收后复活的僵尸会话写件一律拒收）")
    if rec["state"] != "in-flight" or rec.get("owner") is None:
        # ⭐ `4` = **状态前置**不满足（含 `blocked-by:<X>`）—— ⛔ 不是代际号问题：
        #    从前这里走 `refuse()` 缺省值 3，把「被封」印成「CAS 失败」，调用方按 3 去查 `gen` 会白跑。
        return refuse(ctx, gdir, a.id, a.by, op, f"态是 `{rec['state']}`，不是 in-flight"
                      + ("（⭐ 被封的条目：先 `unblock` 再 `release`）" if "block" in rec["state"] else ""), 4)
    if rec["owner"] != a.by:
        return refuse(ctx, gdir, a.id, a.by, op, f"持有者是 {rec['owner']}，不是 {a.by}")
    return None


@locked_group
def a_renew(ctx: Ctx, a) -> int:
    gdir = ctx.group(a.group, write=True)
    gate(ctx, a.by, "renew")
    x = need_entry(ctx, gdir, a.id)
    bad = _owner_ok(ctx, gdir, a, x, "renew")
    if bad is not None:
        return bad
    C.beacon_write(ctx.coop, a.by, item=a.id, gen=x["rec"]["gen"])
    log(ctx, gdir, op="renew", id=a.id, by=a.by, gen=x["rec"]["gen"],
        ttl_min=C.entry_ttl(x["rec"], ctx.ttl),
        hb=C.beacon_path(ctx.coop, a.by).stat().st_mtime)
    out(ctx, f"✅ 续约 {a.id}：{a.by}（gen {x['rec']['gen']}）"
             f"　新 hb = {C.beacon_path(ctx.coop, a.by).stat().st_mtime:.6f}",
        {"id": a.id, "gen": x["rec"]["gen"]})
    return 0


@locked_group
def a_release(ctx: Ctx, a) -> int:
    gdir = ctx.group(a.group, write=True)
    gate(ctx, a.by, "release")
    x = need_entry(ctx, gdir, a.id)
    bad = _owner_ok(ctx, gdir, a, x, "release")
    if bad is not None:
        return bad
    log(ctx, gdir, op="release", id=a.id, by=a.by, gen=x["rec"]["gen"], why=a.why or "")
    out(ctx, f"✅ 释放 {a.id} ⇒ open（gen 不变 = {x['rec']['gen']}；下一个认领者会拿到 gen+1）",
        {"id": a.id, "state": "open"})
    return 0


@locked_group
def a_reclaim(ctx: Ctx, a) -> int:
    """`@locked_group` 已按组日志锁串行化回收与代认领，避免同一过期代次被重复授租。"""
    return _a_reclaim_locked(ctx, a, ctx.group(a.group, write=True))


def _a_reclaim_locked(ctx: Ctx, a, gdir: Path) -> int:
    gate(ctx, a.by, "reclaim")
    x = need_entry(ctx, gdir, a.id)
    rec, lease = x["rec"], x["lease"]
    if not lease["held"]:
        return refuse(ctx, gdir, a.id, a.by, "reclaim", f"态是 `{rec['state']}`，没有可回收的租约", 4)
    if not lease["expired"]:
        return refuse(ctx, gdir, a.id, a.by, "reclaim",
                      f"⛔ 未过期不得回收（{lease['owner']} 的 hb 只落后 {lease['age_s']:.0f}s ≤ "
                      f"TTL {ctx.ttl * 60:.0f}s）", 4)
    n0 = len(C.read_events(gdir)[0])
    log(ctx, gdir, op="reclaim", id=a.id, by=a.by, gen=rec["gen"] + 1, **{
        "from": lease["owner"], "why": lease["why"], "hb": lease["hb"],
        "hb_file": lease["hb_file"], "age_s": lease["age_s"], "ttl_min": ctx.ttl})
    n1 = len(C.read_events(gdir)[0])
    rid = None
    if a.take:
        C.beacon_write(ctx.coop, a.by, item=a.id, gen=rec["gen"] + 2)
        log(ctx, gdir, op="claim", id=a.id, by=a.by, gen=rec["gen"] + 2,
            ttl_min=C.entry_ttl(rec, ctx.ttl),
            hb=C.beacon_path(ctx.coop, a.by).stat().st_mtime)
        rid = rec["gen"] + 2
    out(ctx, f"✅ 已回收 {a.id}：原持有者 {lease['owner']}（{lease['why']}）\n"
             f"   gen {rec['gen']} → {rec['gen'] + 1}　日志 {n0} → {n1} 行"
             + (f"　并已代认领 gen = {rid}" if rid else ""),
        {"id": a.id, "from": lease["owner"], "gen": rec["gen"] + 1,
         "log_lines": [n0, n1], "why": lease["why"], "took": bool(a.take)})
    return 0


@locked_group
def a_review(ctx: Ctx, a) -> int:
    """builder 的牙齿：**无验证命令 ⇒ 不得转 `review`**。"""
    gdir = ctx.group(a.group, write=True)
    gate(ctx, a.by, "review")
    x = need_entry(ctx, gdir, a.id)
    bad = _owner_ok(ctx, gdir, a, x, "review")
    if bad is not None:
        return bad
    cmd = (a.verify_cmd or "").strip()
    if not cmd:
        return refuse(ctx, gdir, a.id, a.by, "review",
                      "builder 的牙齿：无**可复跑验证命令** ⇒ 不得转 review")
    if SELFREPORT_RE.search(cmd):
        return refuse(ctx, gdir, a.id, a.by, "review",
                      f"自报式描述不算验证命令：{cmd!r}（⛔ 要能复跑的命令 ＋ 读数）")
    log(ctx, gdir, op="review", id=a.id, by=a.by, gen=x["rec"]["gen"], verify_cmd=cmd,
        expect=a.expect or "")
    out(ctx, f"✅ {a.id} → review（验证命令已记录）\n"
             f"   验证命令 = {cmd}",
        {"id": a.id, "state": "review", "verify_cmd": cmd})
    return 0


@locked_group
def a_close(ctx: Ctx, a) -> int:
    """收口允许直接完成；只有独立复核与有效判决件同时具备才标为已验证。"""
    gdir = ctx.group(a.group, write=True)
    gate(ctx, a.by, "close")
    x = need_entry(ctx, gdir, a.id)
    rec = x["rec"]
    bucket = C.classify(rec["state"])
    if bucket == "closed":
        return refuse(ctx, gdir, a.id, a.by, "close", f"已是 `{rec['state']}`", 4)
    if bucket not in ("open", "review", "in-flight"):
        return refuse(ctx, gdir, a.id, a.by, "close",
                      f"态是 `{rec['state']}`，不能直接收口", 4)
    if bucket == "in-flight" and rec.get("owner") != a.by:
        return refuse(ctx, gdir, a.id, a.by, "close", "在途租约只能由当前持有者收口", 4)
    if a.gen is not None and int(a.gen) != rec["gen"]:
        return refuse(ctx, gdir, a.id, a.by, "close", f"代际号过旧：{a.gen} ≠ 现读 {rec['gen']}")

    if a.verdict:
        rel = Path(a.verdict)
        if rel.is_absolute() or ".." in rel.parts:
            return refuse(ctx, gdir, a.id, a.by, "close",
                          f"⛔ 判决件必须位于组目录内：{a.verdict!r}", 7)
        candidate = gdir / rel
    else:
        candidate = gdir / f"VERDICT-{a.id}.md"
    vf = candidate if a.verdict or candidate.is_file() else None
    negctl = None
    if vf:
        if not vf.is_file():
            return refuse(ctx, gdir, a.id, a.by, "close",
                          f"缺判决件 `{vf.name}`：按组目录解析到 `{vf}`", 7)
        m = VERDICT_NEG_RE.search(vf.read_text(encoding="utf-8"))
        if not m:
            return refuse(ctx, gdir, a.id, a.by, "close",
                          f"`{vf.name}` 缺负控读数（须 `- **负控**：<命令> ⇒ <读数>`）", 7)
        negctl = m.group(1)[:200]
        if rec.get("reviewed_by") == a.by and not a.degraded_close:
            return refuse(ctx, gdir, a.id, a.by, "close",
                          "同一会话不能为自己的复核结果作独立收口；无独立复核时可不提供 VERDICT 直接收口",
                          7)

    verified = bool(vf and rec.get("reviewed_by") and rec.get("reviewed_by") != a.by)
    degraded = not verified
    d = a.date or time.strftime("%Y-%m-%d", time.gmtime())
    log(ctx, gdir, op="close", id=a.id, by=a.by, gen=rec["gen"], date=d,
        cond=bool(a.cond), degraded=degraded, verified=verified,
        verdict=vf.name if vf else None, negctl=negctl)
    st = f"closed-{d}" + ("#cond" if a.cond else "")
    label = f"已验证（判决 = {vf.name}；负控读数已核）" if verified else "未验证收口"
    out(ctx, f"✅ {a.id} → {st}（{label}）",
        {"id": a.id, "state": st, "verdict": vf.name if vf else None,
         "verified": verified, "degraded": degraded})
    return 0


@locked_group
def a_reopen(ctx: Ctx, a) -> int:
    """退回重做：`review` / `closed`（**含 `#void`**）→ `open`。

    ⭐ **定义域是被界定过的**（⛔ 从前这里**没有任何状态前置**，于是 `reopen` 成了一把万能键）。
    另三个桶各有**自己的、会留痕的**回头路，⛔ 不许从这儿绕：

    | 现态 | 正解 | 绕 `reopen` 的后果 |
    |---|---|---|
    | `in-flight` | `release`（持有者）/ `reclaim`（判它掉线） | 在途租约被**静默抹掉**，原持有者回来接着写（§12.9 同病） |
    | `blocked` | `unblock` | `blocked_by` 与 `--why` 被静默抹掉，阻塞形同虚设 |
    | `open` | —— | 无转换可翻，却照印一行「✅ → open」（**假转换**） |
    """
    gdir = ctx.group(a.group, write=True)
    gate(ctx, a.by, "reopen")
    x = need_entry(ctx, gdir, a.id)
    rec = x["rec"]
    if a.gen is not None and int(a.gen) != rec["gen"]:
        return refuse(ctx, gdir, a.id, a.by, "reopen", f"代际号过旧：{a.gen} ≠ {rec['gen']}")
    b0 = C.classify(rec["state"])
    if b0 not in ("review", "closed"):
        why = {
            "open": f"态已是 `{rec['state']}` ⇒ ⛔ 无转换可翻（`reopen` 不是「回到 open」的同义键）",
            "in-flight": f"⛔ 态是 `{rec['state']}`、持有者 {rec.get('owner')}：`reopen` **不许静默顶替在途租约**"
                         f" ⇒ 持有者退回用 `release`，判它掉线用 `reclaim`（追加日志 ＋ gen 递增）",
            "blocked": f"⛔ 态是 `{rec['state']}`：阻塞的逆动作是 `unblock`"
                       f"（⭐ 它留 `blocked_by` ＋ `--why`）",
        }.get(b0, f"⛔ 不认识的态 `{rec['state']}` ⇒ 先 `doctor` 查日志坏行，⛔ 不猜着翻")
        return refuse(ctx, gdir, a.id, a.by, "reopen", why, 4)
    # ⚠️ 旧有的「持有者自己退回应走 `release`」到此**结构性不可达**：`fold` 在 `review` / `close`
    #    就把 `owner` 清空了 ⇒ 定义域内 `owner` 恒为 `None`。删掉（⛔ 恒真子句不是判据）。
    log(ctx, gdir, op="reopen", id=a.id, by=a.by, gen=rec["gen"], why=a.why or "", was=rec["state"])
    out(ctx, f"✅ {a.id} → open（退自 `{rec['state']}`；阻塞物请写进 `block`）",
        {"id": a.id, "state": "open", "was": rec["state"]})
    return 0


@locked_group
def a_block(ctx: Ctx, a) -> int:
    gdir = ctx.group(a.group, write=True)
    gate(ctx, a.by, "block")
    x = need_entry(ctx, gdir, a.id)
    bad = _owner_ok(ctx, gdir, a, x, "block")
    if bad is not None:
        return bad
    log(ctx, gdir, op="block", id=a.id, by=a.by, gen=x["rec"]["gen"], target=a.target)
    out(ctx, f"✅ {a.id} → blocked-by:{a.target}（⛔ 从此**不可认领**，须 `unblock` 解）",
        {"id": a.id, "state": f"blocked-by:{a.target}"})
    return 0


@locked_group
def a_unblock(ctx: Ctx, a) -> int:
    """解阻塞：`blocked-by:<X>` → `open`。⭐ 它是 `block` 的**逆动作** —— ⛔ 从前没有它，
    `block` 是个**单向死态**（持有者被 `_owner_ok` 挡住 renew/release ⇒ 谁也走不出去）。

    任何有效会话都可解阻塞；状态、代际和审计校验仍按下方逻辑执行。
    """
    gdir = ctx.group(a.group, write=True)
    gate(ctx, a.by, "unblock")
    x = need_entry(ctx, gdir, a.id)
    if C.classify(x["rec"]["state"]) != "blocked":
        return refuse(ctx, gdir, a.id, a.by, "unblock",
                      f"态是 `{x['rec']['state']}`，不是 blocked（⛔ 只能解真阻塞）", 4)
    if a.gen is not None and int(a.gen) != x["rec"]["gen"]:
        return refuse(ctx, gdir, a.id, a.by, "unblock",
                      f"代际号过旧：{a.gen} ≠ 现读 {x['rec']['gen']}")
    log(ctx, gdir, op="unblock", id=a.id, by=a.by, gen=x["rec"]["gen"],
        blocked_by=x["rec"].get("blocked_by"), why=a.why or "")
    out(ctx, f"✅ {a.id} 解阻塞（原 blocked-by:{x['rec'].get('blocked_by')}）⇒ open",
        {"id": a.id, "state": "open"})
    return 0


@locked_group
def a_cancel(ctx: Ctx, a) -> int:
    """**作废**一条建错的条目：`open` → `closed-<日期>#void`。⭐ 它是 `new` 的**逆动作**。

    边界（⛔ 缺一即拒）：

      ① **只在 `open` 态作废** —— 有人认领过 / 走到 review / 已收口的，走 `review`/`close`/`reopen`；
      ② **必须给 `--why`** —— 作废要留痕，否则就是不留痕地抹掉一条账；
      ③ ⛔ **条目不从 `TODO.md` 删除**（ID 一旦分配永不复用 ⇒ 界面上留一行 `#void`）；
      ④ ⭐ **它算「已收口」**（归 `closed` 桶）⇒ 不挡组级终止；但它**豁免判决件**判据
         （作废没有判决可交），由 `progress.py` **单列印出** void 条数（⛔ 不静默算进正常收口）。
    """
    gdir = ctx.group(a.group, write=True)
    gate(ctx, a.by, "cancel")
    x = need_entry(ctx, gdir, a.id)
    b0 = C.classify(x["rec"]["state"])
    if b0 != "open" or x["rec"]["owner"]:
        return refuse(ctx, gdir, a.id, a.by, "cancel",
                      f"态是 `{x['rec']['state']}`（持有者 {x['rec'].get('owner') or '—'}）⇒ "
                      f"⛔ 只有**没人认领过的 `open`** 可作废；已开工的走 `review`/`close`/`reopen`", 4)
    if not (a.why or "").strip():
        return refuse(ctx, gdir, a.id, a.by, "cancel", "⛔ 作废必须给 `--why`（不留痕地抹账）", 4)
    d = a.date or time.strftime("%Y-%m-%d", time.gmtime())
    log(ctx, gdir, op="cancel", id=a.id, by=a.by, gen=x["rec"]["gen"], date=d, why=a.why)
    out(ctx, f"✅ {a.id} → closed-{d}#void（作废；⛔ 条目仍留在 TODO.md，ID 不复用）\n"
             f"   理由 = {a.why}",
        {"id": a.id, "state": f"closed-{d}#void", "why": a.why})
    return 0


# ── 邮箱 ───────────────────────────────────────────────────────────────────────

def a_send(ctx: Ctx, a) -> int:
    """投递：写 `sessions/tmp/` 唯一名 → `os.replace` 进对方 `inbox/`。⭐ 非法消息**不留半条**。"""
    body = a.body or ""
    if a.point:
        body = f"{a.id or ''} · {a.point}\n{body}".lstrip(" ·")
    try:
        C.validate_msg(a.sender, a.to, a.type, a.re, a.point)
        with C.session_lock(ctx.coop, a.to):
            final = C._deliver_locked(
                ctx.coop, a.sender, a.to, a.type, body, a.re, a.point,
                root=persistence.store_root(str(ctx.root)),
            )
            C.outbox_append(ctx.coop, a.sender, a.to, a.type, final.name[:-3])
    except (ValueError, PermissionError) as exc:
        print(f"⛔ 拒绝投递（⛔ 盘上未留下任何半条消息）：{exc}", file=sys.stderr)
        return 2
    out(ctx, f"✅ 已投递 → {a.to}/inbox/{final.name}\n"
             f"   （一消息一文件；目录序 = 到达序。⛔ 投递后内容不得再改）",
        {"file": final.name, "to": a.to, "type": a.type, "re": a.re})
    return 0


def a_peek(ctx: Ctx, a) -> int:
    """**只读**：仅展示请求者所属任务片的消息，不移动任何文件。"""
    try:
        pend = C.mail_pending(
            ctx.coop, a.box, requester=a.by,
            root=persistence.store_root(str(ctx.root)),
        )
    except (PermissionError, AgentOSError) as exc:
        print(f"⛔ 拒绝（未移动任何文件）：{exc}", file=sys.stderr)
        return 6
    if ctx.json:
        print(json.dumps({"box": a.box, "pending": [p.name for p in pend]},
                         ensure_ascii=False, indent=2))
        return 0
    print(f"信箱 {a.box}：未读 {len(pend)} 条")
    for p in pend:
        rec = C.parse_msg(p.read_text(encoding="utf-8"))
        f = rec["fields"]
        print(f"   {p.name}　{f.get('from', '?')} · {f.get('type', '?')}"
              f"{' · re=' + f['re'] if f.get('re') else ''}")
    return 0


def a_drain(ctx: Ctx, a) -> int:
    """消费：`inbox/*` → `read/`（rename，原子）。⛔ 只有本人能动自己的 `read/`。"""
    try:
        got = C.drain(
            ctx.coop, a.box, a.by,
            root=persistence.store_root(str(ctx.root)),
        )
    except (PermissionError, AgentOSError) as exc:
        print(f"⛔ 拒绝（无任何文件被移动）：{exc}", file=sys.stderr)
        return 6
    if ctx.json:
        print(json.dumps({"box": a.box, "consumed": got}, ensure_ascii=False, indent=2))
        return 0
    print(f"信箱 {a.box}：消费 {len(got)} 条（inbox → read）")
    for r in got:
        f = r["fields"]
        print(f"   · {r['stem']}　{f.get('from', '?')} · {f.get('type', '?')}"
              f"\n     {r['body'].strip().splitlines()[0] if r['body'].strip() else '（空正文）'}")
    return 0


def a_ack(ctx: Ctx, a) -> int:
    try:
        sent = C.ack(
            ctx.coop, a.box, a.by, a.stem, no_reply=a.no_reply,
            note=a.note or "", point=a.point,
            root=persistence.store_root(str(ctx.root)),
        )
    except (PermissionError, AgentOSError) as exc:
        print(f"⛔ 拒绝（无任何文件被移动）：{exc}", file=sys.stderr)
        return 6
    except FileNotFoundError as exc:
        print(f"⛔ {exc}", file=sys.stderr)
        return 2
    out(ctx, f"✅ 已回执 {a.stem}（read/{a.stem}.acked.md）"
             + (f"，并回了 `answer`：{sent.name}" if sent else "（--no-reply，未回信）"),
        {"box": a.box, "stem": a.stem, "reply": sent.name if sent else None})
    return 0


# ── status / gc / doctor ───────────────────────────────────────────────────────

def a_status(ctx: Ctx, a) -> int:
    rep = build_status(ctx)
    if ctx.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    for line in render_status(rep, only=a.group, only_id=a.id):
        print(line)
    return 0


def build_status(ctx: Ctx) -> dict:
    groups: dict[str, dict] = {}
    ids = [a for a in (ctx.args_plus or [])]
    for gdir in C.list_groups(ctx.coop):
        d = load(ctx, gdir)
        rows = {}
        for e in d["entries"]:
            r = d["states"].get(e["id"]) or C._blank(e["id"])
            lv = r.get("lease") or C.lease_view(ctx.coop, r, ctx.ttl)
            rows[e["id"]] = {"state": r["state"], "bucket": C.classify(r["state"]),
                             "owner": r.get("owner"), "gen": r["gen"],
                             "expired": lv.get("expired", False), "why": lv.get("why", ""),
                             "void": C.is_void(r["state"]),
                             "consumer": e.get("consumer"), "legacy_state": e.get("legacy_state")}
        orphan = sorted(set(d["states"]) - {e["id"] for e in d["entries"]})
        groups[gdir.name] = {"dir": str(gdir), "entries": rows, "orphan_log_ids": orphan,
                             "bad_lines": d["bad_lines"], "n_events": d["n_events"],
                             "void_ids": sorted(i for i, r in rows.items() if r["void"])}
    boxes = {b: C.mail_count(ctx.coop, b) for b in C.list_boxes(ctx.coop)}
    ended = C.ended_sessions(ctx.coop)
    return {"coop": str(ctx.coop), "ttl_min": ctx.ttl,
            "groups": groups,
            "sessions": [{"session": b["session"], "mtime": b["mtime"],
                          "age_s": C.now() - b["mtime"],
                          "alive": C.now() - b["mtime"] <= ctx.ttl * 60,
                          "ended": b["session"] in ended,
                          "item": (b["card"] or {}).get("item"),
                          "roles": (b["card"] or {}).get("roles")} for b in C.list_beacons(ctx.coop)],
            "mail": boxes, "ids": ids}


def render_status(rep: dict, only: str | None = None, only_id: str | None = None) -> list[str]:
    out_l = [f"coop = {rep['coop']}　租约 TTL = {rep['ttl_min']:g} 分钟（分钟级；⛔ 不用秒级）", ""]
    for name, g in rep["groups"].items():
        if only and name != only:
            continue
        out_l.append(f"[组 {name}]  事件 {g['n_events']} 行"
                     + (f"　⚠️ 坏行 {g['bad_lines']}" if g["bad_lines"] else ""))
        for eid, r in g["entries"].items():
            if only_id and eid != only_id:
                continue
            extra = f"　持有 {r['owner']} gen={r['gen']}" if r["owner"] else ""
            if r["expired"]:
                extra += f"　⚠️ 租约过期（{r['why']}）⇒ 任何会话可 `reclaim`"
            if r["legacy_state"]:
                extra += f"　⚠️ TODO.md 里有遗留态行 `{r['legacy_state']}`（v2 起**不算数**）"
            out_l.append(f"   {eid:<12} {r['state']:<12}{extra}")
        if g["void_ids"]:
            out_l.append(f"   ⚠️ 作废件 {len(g['void_ids'])} 条（`#void`；⭐ 算收口，"
                         f"但**没有判决件**、也不占分母）：{', '.join(g['void_ids'])}")
        if g["orphan_log_ids"]:
            out_l.append(f"   ⚠️ 日志里有点不到条目的 id：{', '.join(g['orphan_log_ids'])}")
    if not only:
        out_l += ["", f"[会话池]（⛔ 只是「谁在跑 / 上次心跳 / 当前条目」，不是组织单位）"]
        for s in rep["sessions"]:
            out_l.append(f"   {'🟢' if s['alive'] else '⚫'} {s['session']:<20} "
                         f"心跳落后 {s['age_s'] / 60:.1f} 分钟　当前 {s['item'] or '—'}"
                         f"　角色 {'/'.join(s['roles'] or ['—'])}"
                         + ("　⏹ 已注销" if s.get("ended") else ""))
        if not rep["sessions"]:
            out_l.append("   （无）")
        out_l += ["", "[邮箱]（一消息一文件；inbox 未读 / read 已消费 / overdue 超期未读）"]
        for b, c in rep["mail"].items():
            out_l.append(f"   {b:<20} inbox {c['inbox']}　read {c['read']}　overdue {c['overdue']}")
        if not rep["mail"]:
            out_l.append("   （无）")
    return out_l


def a_gc(ctx: Ctx, a) -> int:
    """机械回收。⭐ 判据**只有 fs mtime、目录计数与 `SESSION.log` 的行序** ——
    ⛔ 绝不按文件大小 / 哪行最长清。

    ⭐ **会话文件夹的驻留边界**（v2.1 界定；⛔ 从前没界定 ⇒ 一堆文件夹永远堆着）：

    | 格 | 超期后去哪 | 谁定的 |
    |---|---|---|
    | `inbox/`（未读） | → `overdue/`（`--overdue-ttl-min`，默认 1 天） | 别人发的信，⛔ 不随文件夹消失 |
    | `read/`（已消费） | 删（`--read-ttl-days`，默认 7 天） | 本人回看窗口 ⇒ **文件夹最长驻留 = 它** |
    | `overdue/` | → `attic/<会话id>/`（**只增不删**），随后**同一次**可判销毁 | ⭐ 新界定：⛔ 从前它无 TTL、永不搬走 ⇒ 文件夹被**永久钉死** |

    ⛔ **未读信绝不随文件夹一起消失**（`inbox` 非空 ⇒ 本轮回合只搬不销毁）；
    ⛔ **不销毁仍在途的租约持有者**（先 `reclaim` 留痕，同一次计划内生效后即可销毁）。
    """
    plan = gc_plan(ctx, a)
    stale = gc_stale(ctx, a)
    counts: dict[str, int] = {}
    for kind, _, _ in plan:
        counts[kind] = counts.get(kind, 0) + 1
    if not a.exec:
        print("— GC 计划（⛔ dry-run：盘上未改动；加 `--exec` 才动）—")
        for kind, key, meta in plan:
            print(f"   [{kind}] {key}　{json.dumps(meta, ensure_ascii=False)}")
        print(f"合计：{json.dumps(counts, ensure_ascii=False) or '{}'}"
              f"　⛔ 判据只有 fs mtime 与目录计数（⛔ 绝不按文件大小 / 哪行最长清）")
    else:
        skipped = gc_apply(ctx, plan)
        print(f"✅ GC 已执行：{json.dumps(counts, ensure_ascii=False) or '{}'}"
              + (f"　⚠️ 其中 {skipped} 项已消失或因状态变化跳过（⛔ 不静默）" if skipped else ""))
    if stale:
        print(f"⚠️ stale-mail（发出超 {a.stale_min:g} 分钟且无回信）—— ⛔ **只报告**，"
              f"不代答、不代删、不阻塞：")
        for s in stale:
            print(f"   · {s['box']} → {s['to']}　{s['stem']}　已 {s['age_min']:.0f} 分钟未回")
    return 0


def gc_plan(ctx: Ctx, a) -> list[tuple[str, str, dict]]:
    """算 GC 计划（**纯读**，⛔ 不动盘）。

    ⭐ 拆出来是为了让**两处共用同一套判据**：显式 `gc` 与**会话建立时的顺手审视**
    （`sweep_sessions`）—— ⛔ 同一个量算两遍，守卫只改一处时另一处就静默失真。
    阈值一律取自 `a`；**没有该开关的调用方**（如 `session-new`）落回 `cooplib` 的缺省 ⇒ 真源只有一个。
    """
    checkpoint_ttl_days = getattr(a, "checkpoint_ttl_days", C.DEFAULT_CHECKPOINT_TTL_DAYS)
    tmp_ttl_min = getattr(a, "tmp_ttl_min", C.DEFAULT_TMP_TTL_MIN)
    overdue_ttl_min = getattr(a, "overdue_ttl_min", C.DEFAULT_OVERDUE_TTL_MIN)
    read_ttl_days = getattr(a, "read_ttl_days", C.DEFAULT_READ_TTL_DAYS)
    t = C.now()
    plan: list[tuple[str, str, dict]] = []
    group_states: dict[str, dict] = {}
    reclaiming: dict[str, set[str]] = {}
    for gdir in C.list_groups(ctx.coop):
        d = load(ctx, gdir)
        group_states[gdir.name] = d["states"]
        for eid, r in d["states"].items():
            lv = r.get("lease") or C.lease_view(ctx.coop, r, ctx.ttl)
            if r["state"] == "in-flight" and lv.get("expired"):
                plan.append(("reclaim", eid, {"group": gdir.name, "from": lv.get("owner"),
                                              "why": lv.get("why"), "gen": r["gen"] + 1}))
                reclaiming.setdefault(gdir.name, set()).add(eid)
    # ⭐ 租约守卫读的是**本计划生效之后**的视图：同一轮里已被 `reclaim` 的条目不再算「在途」
    #    （⛔ 否则同一次 gc 里前后两处读同一个快照 ⇒ 永远要跑第二遍才收干净）。
    still_held: dict[str, list[str]] = {}
    for gname, states in group_states.items():
        for eid, r in states.items():
            if r["state"] == "in-flight" and r.get("owner") and eid not in reclaiming.get(gname, set()):
                still_held.setdefault(r["owner"], []).append(f"{gname}/{eid}")
    live_set = {s["session"] for s in C.alive_sessions(ctx.coop, ctx.ttl, t)}
    ended = C.ended_sessions(ctx.coop)
    tmpd = ctx.coop / C.SESSIONS_DIR / C.SESSIONS_TMP
    for p in (sorted(tmpd.glob("*")) if tmpd.is_dir() else []):
        age = t - p.stat().st_mtime
        if age > tmp_ttl_min * 60:
            plan.append(("drop-tmp", p.name, {"age_s": age}))
    # Dedicated, hashed checkpoint files only; malformed names/content are preserved.
    checkpoint_dir = ctx.coop / C.CHECKPOINTS_DIR
    if checkpoint_dir.is_dir() and checkpoint_ttl_days >= 0:
        for p in sorted(checkpoint_dir.iterdir()):
            if not p.is_file() or not re.fullmatch(r"[0-9a-f]{64}\.json", p.name):
                continue
            try:
                C.checkpoint_file_payload(p)
                age = t - p.stat().st_mtime
            except (OSError, TypeError, ValueError):
                continue
            if age > checkpoint_ttl_days * 86400:
                plan.append(("drop-checkpoint", p.name, {"age_s": age}))
    # Only explicit coop-managed manifests can authorize handoff cleanup.
    handoff_dir = ctx.coop / C.HANDOFFS_DIR
    if handoff_dir.is_dir():
        for manifest in sorted(handoff_dir.iterdir()):
            if not manifest.is_file() or not re.fullmatch(r"[0-9a-f]{64}\.json", manifest.name):
                continue
            try:
                doc = json.loads(manifest.read_text(encoding="utf-8"))
                name, expires, digest = doc["name"], float(doc["expires_at"]), doc["sha256"]
                stored_name = doc["stored_name"]
                if (not C.HANDOFF_NAME_RE.fullmatch(name) or Path(name).name != name
                        or not re.fullmatch(r"[0-9a-f]{64}", digest)
                        or stored_name != hashlib.sha256(name.encode()).hexdigest() + ".md"):
                    continue
                target = handoff_dir / "documents" / stored_name
                if (target.is_file() and target.resolve().parent == (handoff_dir / "documents").resolve()
                        and C.now() >= expires
                        and hashlib.sha256(target.read_bytes()).hexdigest() == digest):
                    plan.append(("drop-handoff", manifest.name,
                                 {"stored_name": stored_name, "sha256": digest, "expires_at": expires}))
            except (KeyError, TypeError, ValueError, OSError, json.JSONDecodeError):
                continue
    for box in C.list_boxes(ctx.coop):
        stats = C.mail_count(ctx.coop, box)
        bx = C.mail_box(ctx.coop, box)
        read_fs = sorted(bx["read"].glob("*.md")) if stats["read"] else []
        over_fs = sorted(bx["overdue"].glob("*.md")) if bx["overdue"].is_dir() else []
        # ⭐ 「不会再回来」= 判死（名片 mtime 过期）**∨** 已注销（本人说了不跑）。
        #    边界由**这两者**界定，⛔ 不由 mtime 单独猜（注销时不必再等 TTL）。
        gone = (box not in live_set) or (box in ended)
        if stats["inbox"]:
            # ⛔ 未读信绝不随文件夹一起消失：本轮回合**只做这一件事**，其它的等下一轮。
            for p in C._pending_paths(ctx.coop, box):
                age = t - p.stat().st_mtime
                if age > overdue_ttl_min * 60:
                    plan.append(("to-overdue", f"{box}/{p.name}",
                                 {"age_s": age, "box": box, "file": p.name}))
            continue
        if not gone:
            # 会话还活着 ⇒ `read/` 只按保留期删（**回看窗口是给活人的**），⛔ 不碰 overdue、⛔ 不销毁。
            for p in read_fs:
                age = t - p.stat().st_mtime
                if age > read_ttl_days * 86400:
                    plan.append(("drop-read", f"{box}/{p.name}", {"age_s": age}))
            continue
        if still_held.get(box):
            continue        # ⛔ 不砸在途租约的持有者（先让它 `reclaim` 留痕）
        # ⭐ 到这里：**不会再回来** ∧ inbox 空 ∧ 无在途租约 ⇒ 本会话文件夹可销毁。
        #    `read/`：超保留期的删除；**未超期的归档**（⛔ 不删 —— 销毁的是文件夹，不是信）。
        #    `overdue/`：全部归档。归档与销毁在**同一个计划**里成对 ⇒ 一次 gc 收干净。
        keep: list[list[str]] = []
        for p in read_fs:
            age = t - p.stat().st_mtime
            if age > read_ttl_days * 86400:
                plan.append(("drop-read", f"{box}/{p.name}", {"age_s": age}))
            else:
                keep.append(["read", p.name])
        keep += [["overdue", p.name] for p in over_fs]
        if keep:
            plan.append(("to-attic", box, {"files": keep}))
        plan.append(("drop-session", box, {"group": None,
                                           "why": "已注销" if box in ended else "名片 mtime 过期",
                                           "attic": len(keep)}))
    return plan


def gc_apply(ctx: Ctx, plan: list[tuple[str, str, dict]]) -> int:
    """执行 GC 计划 → 返回已消失或因执行时状态变化而跳过的项数。

    ⭐ **唯一的写入口** —— 显式 `gc` 与顺手审视（`sweep_sessions`）都走它
    ⇒ ⛔ 不存在「两套清理口径」（§12.21）。
    ⭐ 计划后出现新信或会话状态变化时，销毁前重检并跳过；所有跳过都计数上报。
    """
    tmpd = ctx.coop / C.SESSIONS_DIR / C.SESSIONS_TMP
    skipped = 0
    for kind, key, meta in plan:
        try:
            if kind == "reclaim":
                gdir = ctx.coop / meta["group"]
                if not gdir.is_dir():
                    skipped += 1    # 组已被并发者归档/搬走 ⇒ 目标态已达成（同 `archive_apply` 口径）
                    continue
                # ⭐ 重检与追加必须在**同一把组锁**里：⛔ 只在锁外重检，`renew`/`claim` 仍能
                #    在检查与追加之间落一行 ⇒ 用计划期的 gen 覆盖别人的在途租约。
                with group_lock(gdir):
                    try:
                        current = (C.entry_states(ctx.coop, gdir, ctx.ttl)["states"].get(key))
                    except Exception:      # noqa: BLE001 — 坏日志/坏记录一律跳过而不是硬写
                        current = None
                    if (current is None
                            or current.get("state") != "in-flight"
                            or current.get("owner") != meta["from"]
                            or current.get("gen") != meta["gen"] - 1
                            or not (current.get("lease") or {}).get("expired")):
                        skipped += 1
                        continue
                    log(ctx, gdir, op="reclaim", id=key, by="gc", gen=current["gen"] + 1,
                        **{"from": current.get("owner"), "why": meta["why"]})
            elif kind == "drop-tmp":
                (tmpd / key).unlink(missing_ok=True)
            elif kind == "drop-handoff":
                if not re.fullmatch(r"[0-9a-f]{64}\.json", key):
                    skipped += 1
                    continue
                handoff_dir = ctx.coop / C.HANDOFFS_DIR
                md = handoff_dir / key
                try:
                    current = json.loads(md.read_text(encoding="utf-8"))
                    stored_name = meta["stored_name"]
                except (OSError, ValueError, KeyError, TypeError):
                    skipped += 1
                    continue
                try:
                    name = current["name"]
                    expires_at = float(current["expires_at"])
                    digest = current["sha256"]
                    current_stored_name = current["stored_name"]
                except (KeyError, TypeError, ValueError):
                    skipped += 1
                    continue
                target = handoff_dir / "documents" / stored_name
                if (not math.isfinite(expires_at)
                        or not isinstance(name, str)
                        or not isinstance(digest, str)
                        or not isinstance(current_stored_name, str)
                        or md.parent.resolve() != handoff_dir.resolve()
                        or not re.fullmatch(r"[0-9a-f]{64}\.md", stored_name)
                        or stored_name != hashlib.sha256(name.encode()).hexdigest() + ".md"
                        or digest != meta["sha256"]
                        or current_stored_name != stored_name
                        or target.resolve().parent != (handoff_dir / "documents").resolve()
                        or not target.is_file()
                        or C.now() < expires_at
                        or hashlib.sha256(target.read_bytes()).hexdigest() != meta["sha256"]):
                    skipped += 1
                    continue
                target.unlink()
                md.unlink(missing_ok=True)
            elif kind == "drop-checkpoint":
                if not re.fullmatch(r"[0-9a-f]{64}\.json", key):
                    skipped += 1
                    continue
                p = ctx.coop / C.CHECKPOINTS_DIR / key
                if p.parent.resolve() != (ctx.coop / C.CHECKPOINTS_DIR).resolve():
                    skipped += 1
                    continue
                try:
                    C.checkpoint_file_payload(p)
                    expired = C.now() - p.stat().st_mtime > getattr(ctx, "checkpoint_ttl_days", C.DEFAULT_CHECKPOINT_TTL_DAYS) * 86400
                except (OSError, TypeError, ValueError):
                    skipped += 1
                    continue
                if expired and getattr(ctx, "checkpoint_ttl_days", C.DEFAULT_CHECKPOINT_TTL_DAYS) >= 0:
                    p.unlink()
                else:
                    skipped += 1
            elif kind == "drop-read":
                b, f = key.split("/", 1)
                (C.mail_box(ctx.coop, b)["read"] / f).unlink(missing_ok=True)
            elif kind == "to-overdue":
                box, f = meta["box"], meta["file"]
                bx = C.mail_box(ctx.coop, box)
                bx["overdue"].mkdir(parents=True, exist_ok=True)
                os.replace(bx["inbox"] / f, bx["overdue"] / f)
            elif kind == "to-attic":
                # ⭐ 归档：`{read,overdue}/` → `sessions/attic/<会话id>/`（**只增不删**）。
                #    ⛔ `attic/` 不是会话（同 `tmp/`：会话 id 必带 `-短后缀`，撞不上）⇒ 不进会话池计数。
                #    ⛔ 源格**逐件记**（`read/` 与 `overdue/` 都可能是源）：硬编码单格会静默漏搬。
                dst = ctx.coop / C.SESSIONS_DIR / C.SESSIONS_ATTIC / key
                dst.mkdir(parents=True, exist_ok=True)
                bx = C.mail_box(ctx.coop, key)
                for cell, f in meta["files"]:
                    dstf = dst / f
                    n = 0
                    while dstf.exists():     # ⭐ 同 id 再登记会撞名 ⇒ ⛔ 不许静默覆盖（归档只增）
                        n += 1
                        dstf = dst / f"{Path(f).stem}.dup{n}{Path(f).suffix}"
                    os.replace(bx[cell] / f, dstf)
                slog(ctx, op="to-attic", session=key, by="gc",
                     files=[f"{cell}/{f}" for cell, f in meta["files"]])
            elif kind == "drop-session":
                # ⭐ 与投递共用目标会话锁；执行时重检，计划后的新信不得随目录销毁。
                with C.session_lock(ctx.coop, key):
                    session = C.session_dir(ctx.coop, key)
                    if not session.is_dir() or C._pending_paths(ctx.coop, key):
                        skipped += 1
                        continue
                    _, card_mtime = C.beacon_read(ctx.coop, key)
                    if (not C.is_ended(ctx.coop, key) and card_mtime is not None
                            and C.now() - card_mtime <= ctx.ttl * 60):
                        skipped += 1
                        continue
                    held = any(
                        r["state"] == "in-flight" and r.get("owner") == key
                        and not (r.get("lease") or C.lease_view(ctx.coop, r, ctx.ttl)).get("expired")
                        for gdir in C.list_groups(ctx.coop)
                        for r in load(ctx, gdir)["states"].values())
                    if held:
                        skipped += 1
                        continue
                    slog(ctx, op="drop-session", session=key, by="gc", why=meta.get("why"))
                    shutil.rmtree(session, ignore_errors=True)
        except FileNotFoundError:
            skipped += 1        # ⭐ 竞态**不是**错误：源件已被并发者收走 ⇒ 目标态已达成
    return skipped


def gc_stale(ctx: Ctx, a) -> list[dict]:
    """「发出超期而无回信」的信 ⇒ **只报告**（⛔ 不代答、⛔ 不代删、⛔ 不阻塞）。

    ⚠️ 它与会话池的处置**无关**（⛔ 不是销毁判据）⇒ 单独一件：只被显式 `gc` 读，
    顺手审视**不跑**它（⛔ 免得每次建会话都空扫一遍所有发件箱）。
    """
    stale_min = getattr(a, "stale_min", C.DEFAULT_STALE_MAIL_MIN)
    t = C.now()
    stale: list[dict] = []
    for box in C.list_boxes(ctx.coop):
        ob = C.mail_box(ctx.coop, box)["root"] / C.OUTBOX_NAME
        if not ob.is_file():
            continue
        replied = set()
        mine = list(C._pending_paths(ctx.coop, box)) + sorted(C.mail_box(ctx.coop, box)["read"].glob("*.md"))
        for p in mine:
            try:
                re_ = C.parse_msg(p.read_text(encoding="utf-8"))["fields"].get("re") or ""
            except (ValueError, OSError):
                continue
            replied.add(re_.replace(".acked", ""))
        for line in ob.read_text(encoding="utf-8").splitlines():
            parts = line.split("\t")
            if len(parts) < 4:
                continue
            try:
                ts = calendar.timegm(time.strptime(parts[0], "%Y%m%dT%H%M%SZ"))
            except ValueError:
                continue
            if t - ts > stale_min * 60 and parts[3] not in replied:
                stale.append({"box": box, "to": parts[1], "stem": parts[3],
                              "age_min": (t - ts) / 60})
    return stale


#: 顺手审视**要动**的四类 ＝ 会话池自己的处置（⛔ 不含 `drop-tmp` 与租约 `reclaim`：
#: 那两件与会话池无关，仍归显式 `gc`）。⭐ 只是一张**子集白名单**，⛔ 不是放宽 / 加严判据 ——
#: 判据仍然是 `gc_plan` 那一套，一个字都不改。
SWEEP_KINDS = ("to-overdue", "to-attic", "drop-session", "drop-read")


def sweep_sessions(ctx: Ctx, a) -> dict:
    """⭐ **把清理分发到「有人开工」这一刻**：会话建立时顺手回收会话池。→ `{human, data}`（⛔ 自己不打印：
    输出走 `session-new` 那一条通道，`--json` 下才不会被插进一行裸文本）。

    ⛔ 不靠「谁记得跑 `gc --exec`」—— 实测那是**没人会跑的**：本仓会话池一度堆到 21 个文件夹、
    最早的死了好几天（§12.21）。谁起会话谁顺带审视一次，判据与 `gc` **逐字同源**（同一个 `gc_plan`
    ＋ 同一个 `gc_apply`）⇒ ⛔ 不存在「两套清理口径」。

    回收边界＝§9.3（`gone` ∧ `inbox/` 空 ∧ 无在途租约），⭐ **不会误伤自己**：
    本函数在名片写完之后调 ⇒ 新会话必在 `live_set` 里。
    """
    plan = [p for p in gc_plan(ctx, a) if p[0] in SWEEP_KINDS]
    if not plan:
        return {"human": "🧹 顺手审视会话池：无主会话 0 个（⛔ 判据同 `gc`）",
                "data": {"planned": {}, "dropped": []}}
    skipped = gc_apply(ctx, plan)
    done: dict[str, int] = {}
    for kind, _, _ in plan:
        done[kind] = done.get(kind, 0) + 1
    dead = [key for kind, key, _ in plan if kind == "drop-session"]
    return {"human": f"🧹 顺手审视会话池：销毁 {len(dead)} 个无主会话"
                     f"{'（' + ', '.join(dead) + '）' if dead else ''}"
                     f"　{json.dumps(done, ensure_ascii=False)}"
                     + (f"　⚠️ {skipped} 项已消失或因状态变化跳过" if skipped else "")
                     + "　⭐ 信已归档 `sessions/attic/`（⛔ 未读信仍在，本轮到不了销毁）",
            "data": {"planned": done, "dropped": dead, "skipped": skipped}}


# ── 组归档：已终局的组搬出主目录（⭐ 清理分发到「建组」这一刻，§9.6）────────────────────

def archive_plan(ctx: Ctx, a) -> list[tuple[str, dict]]:
    """算归档计划（**纯读**，⛔ 不动盘）：哪些组已**终局**、可整体搬进 `<coop>/archive/`。

    ⭐ 判据**不是本函数自造的**：直接取 `progress.py::group_report(...)["terminated"]`
    —— 也就是进度条上印「✅ 组级终止：是」的**那一个量**（⛔ 同一个量算两遍必漂，§12.23）。
    它只表示组内条目均已结束且没有租约挂账；未验证收口由进度条单列，不计作验证通过。
    """
    import progress
    plan: list[tuple[str, dict]] = []
    for gdir in C.list_groups(ctx.coop):
        if C.is_archived(gdir):
            continue                       # 已在归档区 ⇒ 幂等：⛔ 不重复搬
        rep = progress.group_report(ctx.coop, gdir, ctx.ttl)
        if rep["terminated"]:
            plan.append((gdir.name, {"n_entries": rep["total"], "n_closed": rep["closed"],
                                     "from": str(gdir.relative_to(ctx.coop))}))
    return plan


def write_archive_index(ctx: Ctx) -> Path:
    """重写 `<coop>/archive/INDEX.md`：一行一条**已解决任务**的大致介绍。

    ⭐ **派生件**：整件现读重算（⛔ 不手写、⛔ 不追加）⇒ 每次归档后重写一遍即**幂等、可自愈**。
    列 = 组 / 条目 / 一句话 / 收口日期 / 判决件（收口日期取自折出来的态 `closed-<日期>`）。
    """
    arc = ctx.coop / C.ARCHIVE_DIR
    rows: list[str] = []
    n_g = n_e = n_void = 0
    for gdir in C.list_groups(ctx.coop):
        if not C.is_archived(gdir):
            continue
        n_g += 1
        states = C.entry_states(ctx.coop, gdir, ctx.ttl)["states"]
        for e in C.parse_todo(gdir / "TODO.md"):
            st = (states.get(e["id"]) or C._blank(e["id"]))["state"]
            n_e += 1
            void = C.is_void(st)
            n_void += 1 if void else 0
            day = st.split("-", 1)[1] if (C.classify(st) == "closed" and "-" in st) else "—"
            vf = gdir / f"VERDICT-{e['id']}.md"
            # ⛔ 标题是人写的散文：`|` 会把表格截断 ⇒ 换掉（⛔ 静默截断 = 印出半个事实）
            title = (e["title"] or "（无标题）").replace("|", "｜")
            cells = f"`{vf.relative_to(ctx.coop)}`" if vf.is_file() else "—（作废件无判决）"
            rows.append(f"| {gdir.name} | {e['id']} | {title} | {day} | {cells} |")
    p = arc / C.ARCHIVE_INDEX
    C.atomic_write(p,
                   f"# 归档一览（已解决的任务）\n\n"
                   f"> ⭐ **派生件**：由 `coop.py archive` / `group-new` 现算重写，⛔ **不手写、不追加**。\n"
                   f"> 一行 = 一条**已解决**的条目：组 / 条目 / 一句话 / 收口日期 / 判决件。\n"
                   f"> 在跑的清单在 `../<组名>/TODO.md`；本件只记**已终局**的组"
                   f"（整组搬进 `{C.ARCHIVE_DIR}/<组名>/`，⭐ 一件未删）。\n\n"
                   f"合计：**{n_g}** 组 · **{n_e}** 条（其中作废 **{n_void}** 条）\n\n"
                   f"| 组 | 条目 | 一句话 | 收口日期 | 判决件 |\n|---|---|---|---|---|\n"
                   + ("\n".join(rows) if rows else "| —— | —— | （归档区还是空的） | —— | —— |")
                   + "\n")
    return p


def archive_apply(ctx: Ctx, plan: list[tuple[str, dict]]) -> tuple[int, int]:
    """把已终局的组**整体搬**进 `<coop>/archive/`（⭐ 搬，⛔ 不是删：一件不丢），再重写索引。
    → `(搬走数, 已被并发者搬走而跳过数)`。**唯一的写入口** —— 显式 `archive` 与顺手归档都走它。
    """
    import progress
    arc = ctx.coop / C.ARCHIVE_DIR
    arc.mkdir(parents=True, exist_ok=True)
    moved = skipped = 0
    for name, _meta in plan:
        src, dst = ctx.coop / name, arc / name
        if dst.exists() or not src.is_dir():
            skipped += 1            # ⭐ 竞态不是错误：并发者已搬过 ⇒ 目标态已达成（同 `gc_apply` 口径）
            continue
        with group_lock(src):
            # ⭐ 锁内重判：计划 ⇢ 搬之间可能有人 `new` 了一条或 `reopen` ⇒ 这组不再是终局。
            #    ⛔ 搬走它 = 把一条**在跑的活**关进归档区（`ctx.group(write=True)` 之后一律拒写）。
            if not progress.group_report(ctx.coop, src, ctx.ttl)["terminated"]:
                skipped += 1
                continue
            # ⛔ 不留 symlink：留了「主目录还是堆着」等于没清；代价（老路径引用悬空）登记进 INDEX。
            os.replace(src, dst)    # 同一文件系统 ⇒ 原子改名
            moved += 1
    write_archive_index(ctx)
    return moved, skipped


def archive_hint(ctx: Ctx, a) -> dict:
    """建组这一刻把**已终局的组堆积数**报出来（⭐ 只会**读**，⛔ 一个字节都不动盘）。

    ⚠️ **为什么不在这里顺手搬**（与 `session-new` 的 §9.5 不同构 —— 这是**两读并列处的自决**）：
    会话有**可判的死活**（名片 `mtime` 过期 20 分钟 ∧ `inbox/` 空 ∧ 无在途租约）⇒ 判死即搬是对的；
    **组没有死活这一维** —— 「全部条目已收口」只说明**此刻没在跑**，并不说明这组做完了：
    协议**明写**组可继续收新条目（`new --group <既有组>`）。实测（本仓 43 组逐 `LEASE.log`
    重放）：**0 个组**在「曾经全部收口」之后又落过新条目 ⇒ 本仓暂未踩到；但夹具里同类动作
    一撞就中（全套自测的 `api` 组正是这么被试没的）。
    ⇒ 取**最小充分**：搬这个动作**只由显式 `archive` 发起**（dry-run 先列改动集，⚠️ 与本仓
    「物理搬迁先列改动集请求点头」同向），建组时只**报数**、把人指向那条命令。
    """
    plan = archive_plan(ctx, a)
    if not plan:
        return {"human": "🧹 组堆积：已终局的组 0 个（⛔ 判据同 `archive` ＝ 进度条的「组级终止」）",
                "data": {"planned": [], "moved": [], "skipped": 0}}
    names = [n for n, _ in plan]
    return {"human": f"🧹 组堆积：**{len(plan)}** 个组已终局、可搬进 `{C.ARCHIVE_DIR}/`"
                     f"（{'、'.join(names[:6])}{'…' if len(names) > 6 else ''}）"
                     f"⇒ 主目录只剩在跑的组。⭐ **本条不动盘**：先 `coop.py archive`（dry-run 列改动集）、"
                     f"确认后 `coop.py archive --exec`；一览 = `{C.ARCHIVE_DIR}/{C.ARCHIVE_INDEX}`",
            "data": {"planned": [{"group": n, **m} for n, m in plan],
                     "moved": [], "skipped": 0}}


def a_handoff_register(ctx: Ctx, a) -> int:
    try:
        managed = C.register_handoff(ctx.coop, ctx.root, a.path, a.session_id, a.expires_at)
    except (ValueError, OSError) as exc:
        die(f"⛔ handoff 登记拒绝：{exc}", 2)
    print(f"✅ handoff 已移入托管区：{a.path} → {managed.relative_to(ctx.root)}（后续请使用该路径）")
    return 0


def a_checkpoint(ctx: Ctx, a) -> int:
    if a.checkpoint_action == "list":
        try:
            items = C.list_checkpoints(ctx.coop, limit=a.limit)
        except ValueError as exc:
            die(f"⛔ checkpoint list 拒绝：{exc}", 2)
        print(json.dumps(items, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    if a.checkpoint_action == "put":
        try:
            document = json.loads(a.document)
            if a.mission_id:
                document["mission_id"] = a.mission_id
            if a.task_id:
                document["task_id"] = a.task_id
            snapshot = C.checkpoint_source_snapshot(
                ctx.root, exclude=C.checkpoint_path(ctx.coop, a.session_id))
            path = C.write_checkpoint(ctx.coop, a.session_id, document, snapshot)
        except (ValueError, OSError, TypeError) as exc:
            die(f"⛔ checkpoint 拒绝：{exc}", 2)
        print(f"✅ checkpoint 已保存：{path.relative_to(ctx.coop)}")
        return 0
    try:
        payload = C.read_checkpoint(ctx.coop, a.session_id)
        if payload:
            payload["revalidation"] = C.checkpoint_revalidation(
                payload, C.checkpoint_source_snapshot(
                    ctx.root, exclude=C.checkpoint_path(ctx.coop, a.session_id)))
    except (ValueError, OSError) as exc:
        die(f"⛔ checkpoint 无法读取：{exc}", 2)
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) if payload else "null")
    return 0


def a_archive(ctx: Ctx, a) -> int:
    """把**已终局**的组整体搬进归档区（默认 dry-run；`--exec` 才动盘）。

    ⭐ 边界：只搬「进度条已判**组级终止**」的组（判据同源 = `progress.py::group_report`）
    ⇒ **⛔ 在跑的作业面一件不动**。搬运是**搬家不是销毁**：条目 / 日志 / 判决件 / 工单一字未动，
    只是换个目录；⭐ **读数一件不变**（`list_groups` 两处都枚举 ⇒ 分母不漂）。
    """
    plan = archive_plan(ctx, a)
    counts = {"groups": len(plan), "entries": sum(m["n_entries"] for _, m in plan)}
    if not a.exec:
        print("— 归档计划（⛔ dry-run：盘上未改动；加 `--exec` 才动）—")
        for name, meta in plan:
            print(f"   [archive] {name}　{json.dumps(meta, ensure_ascii=False)}")
        print(f"合计：{json.dumps(counts, ensure_ascii=False)}"
              f"　⛔ 判据只有「组级终止」（同 `progress.py`），⛔ 绝不按目录大小 / 多久没动清")
        return 0
    if not plan:
        print(f"✅ 归档：无已终局的组（⛔ 盘上未动）")
        return 0
    moved, skipped = archive_apply(ctx, plan)
    print(f"✅ 已归档：{json.dumps(counts, ensure_ascii=False)}"
          + (f"　⚠️ 其中 {skipped} 个已被并发者搬走" if skipped else "")
          + f"　⭐ 一件未删（整目录搬进 `{C.ARCHIVE_DIR}/`）；"
            f"一览 = `{C.ARCHIVE_DIR}/{C.ARCHIVE_INDEX}`")
    return 0


def a_doctor(ctx: Ctx, a) -> int:
    """体检：白名单外的件 / 无消费者的件 / 遗留态行 / 弱会话名 / 根指令文件预算。"""
    probs: list[dict] = []
    core = set(C.ARTIFACT_CONSUMERS)
    ext = set(C.read_extensions(ctx.coop))
    allowed = core | ext
    for p in sorted(ctx.coop.rglob("*.md")):
        rel = p.relative_to(ctx.coop)
        if C.SESSIONS_DIR in rel.parts:
            continue
        if not C.artifact_has_consumer(rel.name, allowed):
            probs.append({"kind": "无消费者", "path": str(rel),
                          "why": f"白名单（核心 {len(core)} 种 ＋ `{C.EXTENSIONS_NAME}` {len(ext)} 种）"
                                 f"外的形态 = 装饰 ⇒ 删掉、给它一个消费者，"
                                 f"或在 `{C.EXTENSIONS_NAME}` 里声明它"})
    for gdir in C.list_groups(ctx.coop):
        entries = C.parse_todo(gdir / "TODO.md")
        if not entries:
            probs.append({"kind": "空组", "path": f"{gdir.name}/",
                          "why": "0 条目 = **编制残骸**（⭐ 组由活产生：`coop.py group-new` "
                                 "一次建一个，⛔ 不预置阶段 / 职能清单）⇒ 补条目，或删掉这个组目录"})
        for e in entries:
            if e.get("legacy_state"):
                probs.append({"kind": "遗留态行", "path": f"{gdir.name}/TODO.md",
                              "why": f"{e['id']} 里有 `- **状态**：{e['legacy_state']}`；"
                                     f"v2 起**态只认 LEASE.log**（这行不算数）"})
        d = C.entry_states(ctx.coop, gdir, ctx.ttl)
        if d["bad_lines"]:
            probs.append({"kind": "日志坏行", "path": f"{gdir.name}/{C.LOG_NAME}",
                          "why": f"{d['bad_lines']} 行无法解析（⭐ 已跳过并计数，⛔ 未静默丢弃）"})
        nu = sum(r["n_unknown_op"] for r in d["states"].values())
        if nu:
            # ⭐ 这把尺此前**没有消费者**（只计数、不印）⇒ 加上 `new` 事件被误算，它恒 ≥ 条目数。
            probs.append({"kind": "不认识的事件", "path": f"{gdir.name}/{C.LOG_NAME}",
                          "why": f"{nu} 条事件的 `op` 不在状态机的闭集内（⭐ 已跳过并计数，"
                                 f"⛔ 未静默当无操作）"})
    for b in C.list_beacons(ctx.coop):
        if C.weak_session_id(b["session"]):
            probs.append({"kind": "弱会话名", "path": f"{C.SESSIONS_DIR}/{b['session']}/{C.CARD_NAME}",
                          "why": "会话 id 应为「名字 ＋ 短随机后缀」（⛔ 纯 uuid / 纯 hex 认不出是谁）"})
    rd = ctx.root / "AGENTS.md"
    budget = {"file": str(rd), "bytes": rd.stat().st_size if rd.is_file() else 0,
              "budget": C.ROOT_DOC_BUDGET}
    if rd.is_file() and budget["bytes"] > C.ROOT_DOC_BUDGET:
        probs.append({"kind": "根指令超预算", "path": "AGENTS.md",
                      "why": f"{budget['bytes']} > {C.ROOT_DOC_BUDGET} 字节（Codex "
                             f"`project_doc_max_bytes` 默认 32768）⇒ **尾部静默截断**，"
                             f"长细节必须外移到 `docs/`"})
    if ctx.json:
        print(json.dumps({"problems": probs, "root_doc": budget}, ensure_ascii=False, indent=2))
        return 0
    print(f"根指令文件预算：{budget['file']} = {budget['bytes']} 字节 / {budget['budget']}"
          f"（Codex `project_doc_max_bytes` 默认 32768）"
          + ("　⚠️ **超出 ⇒ 尾部静默截断**：长细节必须外移到 `docs/`"
             if budget["bytes"] > C.ROOT_DOC_BUDGET else "　✅ 在预算内"))
    if not probs:
        print("✅ 体检通过：无表外件、无遗留态行、无坏行、无弱会话名")
        return 0
    print(f"⚠️ 共 {len(probs)} 项：")
    for p in probs:
        print(f"   [{p['kind']}] {p['path']} —— {p['why']}")
    return 0


# ── AgentOS 2.0 双规格模型委派与增量信箱 ──────────────────────────────────────────

def a_delegate(ctx: Ctx, a) -> int:
    """面向双规格模型池派发自治 Worker 执行任务。"""
    repo_root = str(ctx.root)
    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)
    from AgentOS.coop import protocol, runner, supervisor, workspace_mgr
    from AgentOS.core.errors import AgentOSError

    task_id = a.id.strip()
    target_group = None
    target_entry = None
    if a.group:
        gdir = ctx.group(a.group)
        d = load(ctx, gdir)
        if task_id in d["by_id"]:
            target_group = gdir
            target_entry = d["by_id"][task_id]
    else:
        for gdir in C.list_groups(ctx.coop):
            if C.is_archived(gdir):
                continue
            d = load(ctx, gdir)
            if task_id in d["by_id"]:
                target_group = gdir
                target_entry = d["by_id"][task_id]
                break

    if target_entry is None:
        die(f"⛔ 全仓未找到任务 `{task_id}`，请先通过 `coop.py new` 创建或指定 --group", 2)

    entry_rec = target_entry["rec"]
    entry_state = C.classify(entry_rec["state"])
    if entry_state == "closed":
        die(f"⛔ 任务 `{task_id}` 状态为 `{entry_rec['state']}`，已处于终态，不能重复委派", 4)
    if entry_state == "blocked":
        die(f"⛔ 任务 `{task_id}` 处于 blocked 状态，请先解除阻塞", 4)

    fields = target_entry["entry"].get("fields", {})
    title = fields.get("目标") or task_id
    requirements = [fields.get("目标")] if fields.get("目标") else [task_id]
    verify_cmd = fields.get("验证") or getattr(a, "verify_cmd", "") or ""
    acceptance_criteria = [verify_cmd] if verify_cmd else [f"Complete implementation of {task_id}"]
    owned_files = [f.strip() for f in (fields.get("范围") or "").split(",") if f.strip()]

    spec = protocol.TaskSpec(
        task_id=task_id,
        mission_id=fields.get("mission") or "MIS-COOP-DELEGATE",
        title=title,
        description=title,
        requirements=requirements,
        acceptance_criteria=acceptance_criteria,
        owned_files=owned_files,
        allowed_tools=["Bash", "Read", "Edit", "Write", "Grep", "Glob"],
        target_model_tier=a.model_class,
        timeout_seconds=float(a.timeout),
    )

    v_fn = None
    if verify_cmd:
        import subprocess

        def _cmd_verifier() -> tuple[bool, str]:
            try:
                res = subprocess.run(
                    verify_cmd,
                    shell=True,
                    cwd=repo_root,
                    capture_output=True,
                    text=True,
                    timeout=min(60.0, float(a.timeout)),
                )
                output = (res.stdout + "\n" + res.stderr).strip()
                passed = (res.returncode == 0)
                reading = output[-500:] if output else f"exit_code={res.returncode}"
                return passed, reading
            except Exception as exc:
                return False, f"Verification command failed: {exc}"

        v_fn = _cmd_verifier

    auto_runner = runner.AutonomousRunner(root=repo_root)
    try:
        result, trace = auto_runner.execute_task(
            spec,
            model_class=a.model_class,
            max_attempts=a.max_attempts,
            verification_fn=v_fn,
            timeout_seconds=float(a.timeout),
        )
    except Exception as exc:
        print(f"⛔ 任务委派执行异常: {exc}", file=sys.stderr)
        return 1

    out_data = {
        "task_id": result.task_id,
        "run_id": trace.run_id,
        "status": result.status,
        "model_used": trace.model_used,
        "model_class": a.model_class,
        "duration_seconds": trace.duration_seconds,
        "total_cost_usd": trace.total_cost_usd,
        "exit_code": trace.exit_code,
        "summary": result.summary,
        "verification_readings": result.verification_readings,
    }

    if ctx.json:
        print(json.dumps(out_data, ensure_ascii=False, indent=2))
    else:
        print(f"=== AgentOS 2.0 任务委派执行完成 ===")
        print(f"任务 ID: {result.task_id}")
        print(f"运行 ID: {trace.run_id} (会话: {trace.session_id})")
        print(f"模型规格: {a.model_class} (实际模型: {trace.model_used})")
        print(f"最终结果: {result.status} (耗时: {trace.duration_seconds:.2f}s, 费用: ${trace.total_cost_usd:.4f})")
        if result.summary:
            print(f"执行摘要: {result.summary[:200]}")
        if result.verification_readings:
            print(f"独立验收读数:\n" + "\n".join(f"  • {r}" for r in result.verification_readings))
        print(f"提示: 请由独立复核者核验证据并执行 `coop.py review/close` 进入终态。")

    return 0 if result.status == "SUCCESS" else 1


def a_delegate_status(ctx: Ctx, a) -> int:
    """查询指定运行 ID (run_id) 或会话空间状态。"""
    repo_root = str(ctx.root)
    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)
    from AgentOS.coop import supervisor, workspace_mgr
    from AgentOS.core.errors import AgentOSError

    ws_mgr = workspace_mgr.WorkspaceManager(root=repo_root)
    sup = supervisor.Supervisor(ws_mgr=ws_mgr, root=repo_root)

    identifier = a.run_id.strip()
    try:
        info = sup.query_worker(identifier)
    except AgentOSError as exc:
        print(f"⛔ {exc}", file=sys.stderr)
        return 2

    if ctx.json:
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0

    print(f"=== AgentOS 2.0 运行状态 [{info['run_id']}] ===")
    print(f"会话 ID: {info['session_id']}")
    print(f"模型规格: {info['model_class']}")
    print(f"关联任务: {info['task_id'] or '（无）'}")
    print(f"探活状态: {info['status']} (PID: {info['pid'] or '（无）'})")
    print(f"当前代际: {info['incarnation']} (令牌: {info['fencing_token']})")
    if info.get("last_heartbeat"):
        print(f"最近心跳: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(info['last_heartbeat']))}")
    if info.get("latest_checkpoint"):
        ckpt = info["latest_checkpoint"]
        print(f"最新断点: {ckpt.get('data', {}).get('status', '未知')} (摘要: {ckpt.get('data', {}).get('summary', '')[:100]})")
    return 0


def a_delegate_cancel(ctx: Ctx, a) -> int:
    """取消指定的运行任务并终止 Worker 进程。"""
    repo_root = str(ctx.root)
    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)
    from AgentOS.coop import supervisor, workspace_mgr
    from AgentOS.core.errors import AgentOSError

    ws_mgr = workspace_mgr.WorkspaceManager(root=repo_root)
    sup = supervisor.Supervisor(ws_mgr=ws_mgr, root=repo_root)

    identifier = a.run_id.strip()
    try:
        res = sup.cancel_worker(identifier)
    except AgentOSError as exc:
        print(f"⛔ {exc}", file=sys.stderr)
        return 2

    if ctx.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"✅ 已成功取消 Worker [{res['run_id']}] (会话: {res['session_id']}, 终止进程: {res['killed']})")
    return 0


def a_mail(ctx: Ctx, a) -> int:
    """AgentOS 2.0 增量结构化信箱操作。"""
    repo_root = str(ctx.root)
    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)
    from AgentOS.coop import protocol, workspace_mgr
    from AgentOS.core.errors import AgentOSError

    ws_mgr = workspace_mgr.WorkspaceManager(root=repo_root)

    if a.mail_action == "receive":
        session_id = a.session.strip()
        try:
            msgs = ws_mgr.fetch_inbox(
                session_id,
                unread_only=a.unread_only,
                requester_id=a.requester,
                limit=a.limit,
            )
        except AgentOSError as exc:
            print(f"⛔ {exc}", file=sys.stderr)
            return 2
        if ctx.json:
            print(json.dumps([m.to_dict() for m in msgs], ensure_ascii=False, indent=2))
            return 0
        print(f"会话 {session_id} 收件箱显示 {len(msgs)} 条（上限 {a.limit} 条）")
        for m in msgs:
            priority_mark = f"[{m.priority}] " if m.priority != "NORMAL" else ""
            print(f"  • {m.message_id} {priority_mark}from: {m.sender} type: {m.message_type}")
            body_summary = json.dumps(m.body, ensure_ascii=False)[:100]
            print(f"    正文: {body_summary}")
        return 0

    elif a.mail_action == "ack":
        session_id = a.session.strip()
        msg_id = a.message_id.strip()
        try:
            acked_env = ws_mgr.ack_message(
                session_id, msg_id, requester_id=a.requester
            )
        except AgentOSError as exc:
            print(f"⛔ {exc}", file=sys.stderr)
            return 2
        if ctx.json:
            print(json.dumps(acked_env.to_dict(), ensure_ascii=False, indent=2))
        else:
            print(f"✅ 消息 {msg_id} 已确认并移入归档区 (会话: {session_id})")
        return 0

    elif a.mail_action == "send":
        sender = a.sender.strip()
        recipient = a.to.strip()
        body_raw = a.body.strip()
        try:
            body = json.loads(body_raw)
        except Exception:
            body = {"text": body_raw}

        env = protocol.MessageEnvelope(
            sender=sender,
            recipient=recipient,
            message_type=a.type,
            body=body,
            task_id=getattr(a, "task_id", "") or "",
            priority=getattr(a, "priority", "NORMAL"),
        )
        try:
            ws_mgr.send_message(env, sender_id=a.requester)
        except AgentOSError as exc:
            print(f"⛔ 投递失败: {exc}", file=sys.stderr)
            return 2
        if ctx.json:
            print(json.dumps(env.to_dict(), ensure_ascii=False, indent=2))
        else:
            print(f"✅ 结构化信封已投递 → {recipient}/inbox/{env.message_id}.json")
        return 0

    return 2


# ── CLI ────────────────────────────────────────────────────────────────────────

def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="协作协议 v2 动作入口（工具中立）")
    ap.add_argument("--root", default=".", help="项目根（默认当前目录；给 coop 目录本身也认）")
    ap.add_argument("--ttl-min", type=float, default=None,
                    help=f"租约 TTL 分钟（默认 {C.DEFAULT_TTL_MIN:g}；也可用环境变量 COOP_TTL_MIN）")
    ap.add_argument("--json", action="store_true")
    sub = ap.add_subparsers(dest="action", required=True)

    p = sub.add_parser("group-new", help="按需建**一个**组（⭐ 组由活产生；⛔ 不预置清单）")
    p.add_argument("--name", required=True, help="组名（`[A-Za-z0-9][A-Za-z0-9._-]{0,63}`）")
    p.add_argument("--by", required=True, help="建组者（门禁同 `new`：需 orchestrator）")
    p.set_defaults(fn=a_group_new)

    p = sub.add_parser("session-new", help="起一个会话（id ＋ 名片 ＋ 角色）")
    p.add_argument("--name", required=True)
    p.add_argument("--sid", help="显式指定 id（默认 `名字-短随机后缀`）")
    p.add_argument("--roles", help=f"逗号分隔，闭集 = {'/'.join(ROLES)}（默认 {'/'.join(DEFAULT_ROLES)}）")
    p.set_defaults(fn=a_session_new)

    p = sub.add_parser("session-end", help="⭐ 显式注销会话（本人的出口；⛔ 不删文件夹，销毁是 gc 的活）")
    p.add_argument("--by", required=True, help="注销者（⛔ 只有本人能注销自己）")
    p.add_argument("--session", help="被注销者；给了就必须 = `--by`（越权即拒，rc=6）")
    p.add_argument("--why", help="注销理由（可空）")
    p.set_defaults(fn=a_session_end)

    p = sub.add_parser("beacon", help="心跳：刷新自己的名片 mtime")
    p.add_argument("--by", required=True)
    p.add_argument("--item")
    p.add_argument("--gen", type=int)
    p.set_defaults(fn=a_beacon)

    p = sub.add_parser("new", help="创建任务（只要求 ID 与目标，其余字段按需填写）")
    p.add_argument("--by", required=True)
    p.add_argument("--group", required=True)
    p.add_argument("--id", required=True)
    p.add_argument("--title")
    p.add_argument("--goal", help="① 目标（可判定，单行）")
    p.add_argument("--cmd", action="append", help="可选的验证命令（可重复）")
    p.add_argument("--expect", help="可选的期望读数")
    p.add_argument("--boundary", help="可选边界（不许碰的路径 / 禁令）")
    p.add_argument("--consumer", help="可选消费者（谁读产物）")
    p.add_argument("--dep", help="可选依赖（无前置时可省略）")
    p.add_argument("--ttl-min-task", type=float, help="可选时限（分钟）")
    p.add_argument("--doc", help="可选文档锚点 `<路径>::<锚点>`")
    p.add_argument("--type", default="N", choices=list(C.WORK_TYPES))
    p.add_argument("--rollback")
    p.add_argument("--redline", action="store_true", help="触碰红线 ⇒ 拒建（留给人）")
    p.set_defaults(fn=a_new)

    for name, fn in (("claim", a_claim), ("renew", a_renew), ("release", a_release),
                     ("reclaim", a_reclaim), ("review", a_review), ("close", a_close),
                     ("reopen", a_reopen), ("block", a_block),
                     ("unblock", a_unblock), ("cancel", a_cancel)):
        p = sub.add_parser(name)
        p.add_argument("--by", required=True)
        p.add_argument("--group", required=True)
        p.add_argument("--id", required=True)
        p.add_argument("--gen", type=int, help="你手上那一代的代际号（⭐ 僵尸写件会因它过旧而被拒）")
        p.set_defaults(fn=fn)
        if name == "claim":
            p.add_argument("--max-per-session", type=int, default=1, help="在途件数封顶（每条会话）")
            p.add_argument("--max-inflight", type=int, default=8, help="在途件数封顶（每组）")
        if name == "reclaim":
            p.add_argument("--take", action="store_true", help="回收后立即代认领（gen 再 +1）")
        if name in ("release", "reopen", "unblock"):
            p.add_argument("--why")
        if name == "cancel":
            p.add_argument("--why", required=True, help="⭐ 作废必须留痕（⛔ 不许不留痕地抹账）")
            p.add_argument("--date", help="作废日期（默认 UTC 今天）")
        if name == "block":
            p.add_argument("--target", required=True, help="阻塞物 ID（⛔ 要可判定，不写「等一等」）")
        if name == "review":
            p.add_argument("--verify-cmd", required=True, help="builder 的牙齿：无它不得转 review")
            p.add_argument("--expect")
        if name == "close":
            p.add_argument("--date")
            p.add_argument("--verdict",
                           help="判决件。⭐ **与缺省同一基准 = 组目录**：裸名与相对路径都按 "
                                "`<组>/` 解析（缺省 = `<组>/VERDICT-<ID>.md`）；要放到组外请给"
                                "**绝对路径**。⛔ 不再按 CWD 解析（同一裸名两种基准 ⇒ "
                                "只写文件名会被误报「缺判决件」，见 `GAP-SICP-0008`）")
            p.add_argument("--cond", action="store_true", help="条件过 ⇒ `#cond`（须当场落新条目）")
            p.add_argument("--degraded-close", action="store_true",
                           help="⚠️ 无第二会话时的**显式降级**收口（落 degraded: true，进度条单列）")

    p = sub.add_parser("send", help="投递一条消息（一消息一文件）")
    p.add_argument("--from", dest="sender", required=True)
    p.add_argument("--to", required=True)
    p.add_argument("--type", required=True, help=f"闭集 = {'/'.join(C.MSG_TYPES)}")
    p.add_argument("--body", default="")
    p.add_argument("--re", help="回的是哪一条（被回信的文件名主干）")
    p.add_argument("--id", help="工单 ID（会作为正文首行的指针前缀）")
    p.add_argument("--point", help="`文件::锚点`（handoff / review-request / blocked 必填）")
    p.set_defaults(fn=a_send)

    p = sub.add_parser("peek", help="只读看一眼未读（⛔ 仅当前任务片；不移动文件）")
    p.add_argument("--box", required=True)
    p.add_argument("--by", required=True, help="请求者会话 ID（必须是该信箱本人）")
    p.set_defaults(fn=a_peek)

    p = sub.add_parser("drain", help="消费：inbox → read（⛔ 只有本人能动自己的 read/）")
    p.add_argument("--box", required=True)
    p.add_argument("--by", required=True)
    p.set_defaults(fn=a_drain)

    p = sub.add_parser("ack", help="回执：标记 .acked ＋ 可选回一条 answer")
    p.add_argument("--box", required=True)
    p.add_argument("--by", required=True)
    p.add_argument("--stem", required=True)
    p.add_argument("--no-reply", action="store_true")
    p.add_argument("--note", default="")
    p.add_argument("--point")
    p.set_defaults(fn=a_ack)

    p = sub.add_parser("status", help="现读一切")
    p.add_argument("--group")
    p.add_argument("--id")
    p.set_defaults(fn=a_status)

    p = sub.add_parser("gc", help="机械回收（默认 dry-run；判据只有 fs mtime 与目录计数）")
    p.add_argument("--exec", action="store_true")
    p.add_argument("--read-ttl-days", type=float, default=C.DEFAULT_READ_TTL_DAYS)
    p.add_argument("--overdue-ttl-min", type=float, default=C.DEFAULT_OVERDUE_TTL_MIN)
    p.add_argument("--stale-min", type=float, default=C.DEFAULT_STALE_MAIL_MIN)
    p.add_argument("--tmp-ttl-min", type=float, default=C.DEFAULT_TMP_TTL_MIN)
    p.add_argument("--checkpoint-ttl-days", type=float, default=C.DEFAULT_CHECKPOINT_TTL_DAYS)
    p.set_defaults(fn=a_gc)

    p = sub.add_parser("handoff-register", help="显式登记仓库根 HANDOFF-*.md 的 owner 与过期时刻")
    p.add_argument("--path", required=True, help="仓库根下的文件名，例如 HANDOFF-task.md")
    p.add_argument("--session-id", required=True)
    p.add_argument("--expires-at", required=True, help="带时区的 ISO-8601 时刻，例如 2026-11-01T00:00:00Z")
    p.set_defaults(fn=a_handoff_register)

    p = sub.add_parser("checkpoint", help="显式保存/读取 Claude Code session_id 检查点；不自动捕获对话")
    cp = p.add_subparsers(dest="checkpoint_action", required=True)
    q = cp.add_parser("list", help="列出近期可供新 Claude Code session 续接的 checkpoint 摘要")
    q.add_argument("--limit", type=int, default=10)
    for action in ("put", "get"):
        q = cp.add_parser(action)
        q.add_argument("--session-id", required=True)
        if action == "put":
            q.add_argument("--document", required=True, help="JSON summary with completed/remaining/verification/next_prompt")
            q.add_argument("--mission-id", help="link to the authoritative AgentOS Mission")
            q.add_argument("--task-id", help="link to the authoritative AgentOS Task")
    p.set_defaults(fn=a_checkpoint)

    p = sub.add_parser("archive", help="⭐ 把**已终局**的组整体搬进 `archive/`（默认 dry-run；判据 = 进度条的「组级终止」）")
    p.add_argument("--exec", action="store_true")
    p.set_defaults(fn=a_archive)

    p = sub.add_parser("doctor", help="体检")
    p.set_defaults(fn=a_doctor)

    # AgentOS 2.0 双规格模型调度与增量邮箱
    p = sub.add_parser("delegate", help="面向双规格模型池派发自治 Worker 执行任务")
    p.add_argument("id", help="任务 ID")
    p.add_argument("--class", dest="model_class", choices=("subordinate", "superior"), default="subordinate",
                   help="模型规格档位 (默认: subordinate)")
    p.add_argument("--group", help="所属组 (缺省全仓检索)")
    p.add_argument("--by", help="发起者会话 ID")
    p.add_argument("--max-attempts", type=int, default=2, help="自治重试最大次数 (默认: 2)")
    p.add_argument("--timeout", type=float, default=180.0, help="执行超时秒数 (默认: 180.0)")
    p.add_argument("--verify-cmd", help="可选显式覆盖的验收命令")
    p.set_defaults(fn=a_delegate)

    p = sub.add_parser("delegate-status", help="查询指定运行 ID (run_id) 或会话空间状态")
    p.add_argument("run_id", help="运行 ID 或 session_id")
    p.set_defaults(fn=a_delegate_status)

    p = sub.add_parser("delegate-cancel", help="取消指定的运行任务并终止 Worker 进程")
    p.add_argument("run_id", help="运行 ID 或 session_id")
    p.set_defaults(fn=a_delegate_cancel)

    p = sub.add_parser("mail", help="AgentOS 2.0 增量结构化信箱操作")
    mail_sub = p.add_subparsers(dest="mail_action", required=True)

    p_recv = mail_sub.add_parser("receive", help="增量读取会话收件箱")
    p_recv.add_argument("--session", required=True, help="会话 ID")
    p_recv.add_argument("--requester", help="调度入口提供的请求者会话 ID；缺失时拒绝，不从目标推导")
    p_recv.add_argument("--limit", type=int, default=10, help="读取条数上限 (默认: 10)")
    p_recv.add_argument("--unread-only", action="store_true", default=True, help="仅读取未 ACK 消息")

    p_ack = mail_sub.add_parser("ack", help="确认处理完毕指定消息并移入归档")
    p_ack.add_argument("message_id", help="消息 ID")
    p_ack.add_argument("--session", required=True, help="会话 ID")
    p_ack.add_argument("--requester", help="调度入口提供的请求者会话 ID；缺失时拒绝，不从目标推导")

    p_send = mail_sub.add_parser("send", help="向指定会话投递结构化信封")
    p_send.add_argument("--from", dest="sender", required=True, help="信封中的发送者会话 ID")
    p_send.add_argument("--requester", required=True, help="真实当前发送者会话 ID（不从信封推导）")
    p_send.add_argument("--to", required=True, help="接收者会话 ID")
    p_send.add_argument("--type", required=True, help="消息类型 (REQUEST/RESPONSE/NOTICE/DECISION_REQUEST/DECISION/CONTROL/TASK_ASSIGN/TASK_RESULT)")
    p_send.add_argument("--body", required=True, help="消息正文内容 (文本或 JSON 字符串)")
    p_send.add_argument("--task-id", default="", help="关联的任务 ID")
    p_send.add_argument("--priority", default="NORMAL", choices=("LOW", "NORMAL", "HIGH", "CRITICAL"), help="优先级")
    p.set_defaults(fn=a_mail)

    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    ctx = Ctx(args)
    ctx.args_plus = []
    return args.fn(ctx, args)


if __name__ == "__main__":
    sys.exit(main())
