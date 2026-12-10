#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一键在目标项目落地协作骨架 v2。

    python3 tools/coop_init.py --root <项目根> --groups core,api          # **默认 dry-run**：只印计划
    python3 tools/coop_init.py --root <项目根> --groups core,api --exec   # 真写
    python3 tools/coop_init.py --root <项目根> --groups core,api --exec --force   # 覆盖**本工具建的**骨架件

落成（相对 `<项目根>`）：

    AGENTS.md                   ← 项目指令 SSOT（不存在则建；存在则**只追加**一段协作协议段，⛔ 不改正文）
    CLAUDE.md                   ← Claude Code 的桥（`@AGENTS.md`；**仅在不存在时**创建，⛔ 绝不改既有件）
    coop/PROTOCOL.md       ← 协议正文（自本套件拷贝）
    coop/README.md         ← 人的入口
    coop/tools/*.py        ← cooplib / coop / progress / coop_init / selftest（整组拷贝）
    coop/sessions/tmp/     ← 会话池：一个顶层，一个会话一个文件夹（名片 ＋ 邮箱同在里面）＋ 投递中转
    coop/<组>/{GOAL,TODO,WORKLOG}.md

⭐ **幂等**：已存在的文件**一律不覆盖**（除非 `--force`，且 `--force` 只对本工具建的骨架件生效；
   `AGENTS.md` / `CLAUDE.md` **任何时候都不覆盖**）。重跑 = 只补齐缺的那几个。
⚠️ 默认 dry-run（照本套件惯例：**驱动时须显式 `--exec`**，否则什么都没跑）。
⚠️ 收尾会印一行**根指令文件预算读数**（`AGENTS.md` 字节数 / 32768）—— 超了就是**静默截断**。
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cooplib as C  # noqa: E402

KIT = Path(__file__).resolve().parents[1]          # 套件根（部署后 = <项目根>/coop）
BEGIN = "<!-- coop-protocol:begin -->"
END = "<!-- coop-protocol:end -->"
COPY = ("PROTOCOL.md", "README.md", "AGENTS.template.md")
COPY_TOOLS = ("cooplib.py", "coop.py", "progress.py", "coop_init.py", "selftest.py")

TODO_TPL = """# {g} · 未实现清单（施工台账）

> ⛔ **只追加**：ID 一旦分配**永不复用**（不复用才允许互相引用）。
> ⭐ **态不写在本件里** —— 态只认 `LEASE.log`，由 `../tools/coop.py` 落、由 `../tools/progress.py` 现算。
> ⚠️ 在本件里手写 `- **状态**：…` **不算数**（只会被 `doctor` 报成「遗留态行」）。
> 格式 = `../PROTOCOL.md::§3`；创建任务用 `../tools/coop.py new`（6 项缺一 ⇒ **拒建**）。

## 条目格式（⭐ 由 `coop.py new` 生成，机器认的就是这个形状）

    #### {g}-001 · 一句话标题
    - **目标**：<可判定的一句话>
    - **判据**：`<机器可核的验证命令>` ⇒ 期望读数 `<含可比值>`
    - **边界**：⛔ <不许碰的路径 / 禁令>
    - **消费者**：<谁读这个产物；⛔ 没有消费者 = 装饰 ⇒ 删掉>
    - **依赖**：<前置 ID | none>（有前置 ⇒ **不得并行**）
    - **时限**：<分钟；超期由 `gc` 回收>
    - **类**：`N`
    - **回滚点**：<…>

**状态机（态只认日志；每次转换都由 `coop.py` 落一行）**：

| 转换 | 命令 | 牙齿（= 约束，不是自称） |
|---|---|---|
| 创建 | `coop.py new` | 6 项缺一 ⇒ **拒建**；只有 `orchestrator` 能创建 |
| 认领 | `coop.py claim` | 取租约，`gen` 递增；在途件数封顶；有前置依赖未 closed ⇒ 拒 |
| 续约 | `coop.py renew` | 刷自己的名片 mtime（⭐ 判活只读它） |
| 转 review | `coop.py review` | `builder` 的牙齿：**无可复跑验证命令 ⇒ 拒** |
| 收口 | `coop.py close` | `verifier` 的牙齿：**判决缺负控读数 ⇒ 拒收**；⛔ 产出者不得自翻 |
| 回收 | `coop.py reclaim` | 只在 `now - hb > TTL` 时允许；**追加日志 ＋ gen 递增**；旧 gen 的写一律拒收 |

---

<!-- 第一条由 `coop.py new` 追加到这里 -->
"""

GOAL_TPL = """# {g} · 组目标（稳定件，少改）

## 1. 总目标

<一句话：本组负责交付什么、给谁用。>

## 2. 判据（能复跑）

- **组级终止** = `python3 coop/tools/progress.py --group {g}` 读到 `✅ 组级终止：是`
  （判据 = `../PROTOCOL.md::§6`：① 有条目 ② 全部收口 ③ 每条 `closed` 都有 `VERDICT-<ID>.md`
   ④ 无挂账（含**租约过期**））。
- <本项目自己的验收判据：命令 ＋ 读数。⛔ 判据必须**能为假**：拿一个已知会违反的构造确认它会报红。>

## 3. 边界（⛔ 不做什么）

- ⛔ 不改别的组的目录与 `TODO.md`；跨组改动先**投一条 `handoff` 消息**给对方。
- <本项目的红线。>

## 4. 可重启三件套（⛔ 缺一即「不可重启」）

| 要知道 | 读 |
|---|---|
| 活干到哪了 | `python3 coop/tools/progress.py --group {g} --verbose` ＋ `coop.py status` |
| 上一步干了什么、碰了哪些文件 | `WORKLOG.md` **最后一条** |
| 本组边界与判据 | 本件（`GOAL.md`） |
"""

WORKLOG_TPL = """# {g} · 工作记录表（WORKLOG，可重启性承重件）

> ⛔ **只追加、不删、⛔ 不整文件 `Write`**（并发写者会静默互相作废）。每次收尾追加**一条（≤10 行）**；
> 超预算的论证写进项目自有的过程件（判决件 / 契约件之类；形态由 `coop/EXTENSIONS.tsv` 声明），⛔ 不进本件。
> ⚠️ 时刻**不自报**：要时刻就 `stat -c '%y' <file>` 现读 fs `mtime`。

## 记录格式（⭐ 逐字照抄）

    ### <会话id> · `<工单ID>`
    - **做了什么**：一句话（写具体产出，⛔ 不写「推进了」）。
    - **怎么验的**：`<可复跑命令>` ⇒ `<读数>`（⛔ 没读数写「未验」，⛔ 不写「已验证」）。
    - **碰了哪些文件**：`<完整路径>`（中断后找回半成品的唯一线索）。
    - **卡在哪**：无 / 一句话（含阻塞物 ID）。
    - **下一步第一件事**：具体到能直接开跑的那一件。

## 接班三步（⛔ 一步不许跳）

1. `python3 coop/tools/progress.py --group {g} --verbose` ⇒ 拿到在途工单与**租约是否过期**；
2. 读**本件最后一条** ⇒ 拿到「碰了哪些文件」与「下一步第一件事」；
3. **现读那些文件**（`git status` ＋ 打开看半成品）——记录是**意图**、盘上是**事实**，不一致时**以盘上为准**；
   然后追加一条【接管】记录（上一条记录的落盘时刻 = `stat -c '%y' WORKLOG.md` 现读）。
4. 接管别人的租约 ⇒ 先 `coop.py reclaim`（**追加日志 ＋ gen 递增**），⛔ 不许静默顶替。

---
"""

AGENTS_TAIL = """
{begin}
## 多会话 / 多工具协作（`coop/`）

> ⛔ 本节由 `coop/tools/coop_init.py` 追加；**改协作协议请改 `coop/PROTOCOL.md`**，
> ⛔ 不要在本节里展开正文（两处必漂）。

**任何 AI coding agent 进本项目干活，一律照下面三步接入**（⛔ 不为某个工具另起一套流程、另记一本账）：

1. 读本文件（`AGENTS.md`，项目指令**唯一 SSOT**）；
2. 读 `coop/PROTOCOL.md`（协议正文）与 `coop/EXTENSIONS.tsv`（本项目自有的过程件形态，若存在）；
3. 跑 `python3 coop/tools/coop.py session-new --name <你的名字>` 拿**会话 id 与名片**，
   再 `coop.py claim` 认领清单里 `open` 的条目（⛔ 认领**只经工具**，不手改文件、⛔ 不在对话里宣称）。

**承重的五条**（全文以 `coop/PROTOCOL.md` 为准）：

1. **一组 = 一张 `TODO.md` 清单**，谁闲谁认领；⛔ 无席位、⛔ 不分片、⛔ 不规定人数（**一个人也要能跑**）。
2. **态只认 `LEASE.log`**（`coop.py` 落的行），⛔ `TODO.md` 里手写的状态字**不算数**。
   认领 = **租约**（`claimed-by` / `claimed-at` / `hb` / `gen`）；过期租约**谁都能回收**，回收**追加日志 ＋ gen 递增**；
   旧 `gen` 的写**一律拒收**（防被掐断后复活的僵尸会话）。
3. ⭐ **唯一硬约束的推广**：**同一转换的产出者 ≠ 复核者**（`review → closed` 必须非产出者翻）；
   没有第二会话时**降级为显式标注**（`--degraded-close`，进度条单列印出），⛔ 不是卡死。
4. **邮箱一消息一文件**（`coop/sessions/<会话id>/{inbox,read}/`）：一个会话一个文件夹，名片（`CARD.md`）
   与邮箱同在里面；任何人可投递别人的 `inbox/`；⛔ **只有本人能动自身 `read/`**。⛔ **任何会话不得阻塞等回信**。
   ⭐ **收工就签字注销**：`coop.py session-end --by <会话id>`（⛔ 不删文件夹，销毁是 `gc` 的活）；
   ⭐ **起会话也顺手清一次**：`session-new` 顺带扫会话池、把无主的收掉（`PROTOCOL.md::§9.3` / `::§9.5`）
   ⇒ ⛔ 清理不靠「谁记得跑 `gc`」。
   ⭐ **组终局了就别再占 `coop/` 根**：`coop.py archive`（dry-run 先列改动集）→ `--exec` 把已终局的组
   **整体**搬进 `coop/archive/`，`archive/INDEX.md` 一行一条已解决任务；判据 = 进度条的「组级终止」，
   ⛔ 不按大小 / 多久没动清；归档组**只读**，接着干请重建组（`PROTOCOL.md::§9.6`）。
5. **进度机器现算，⛔ 不手写**：`python3 coop/tools/progress.py --verbose`。

**进组即适用的四条禁令**：⛔ 过程件不新增 `.md`（白名单 = `PROTOCOL.md::§10`，表外的件由 `doctor` 报出）；
⛔ 组未终止不报告；⛔ 小的技术问题不上抛（自决；只有**花钱 / 上线 / 改红线**三件上抛）；
⛔ 不写固定 `/tmp/xxx` 路径（临时态一律 `tempfile.TemporaryDirectory()`）。

**工具差异（⛔ 只影响「怎么读到本文件」，不影响协作本身）**：

| 工具 | 怎么拿到项目指令 |
|---|---|
| Claude Code | 经 `CLAUDE.md` 的 `@AGENTS.md` import 读到本文件（⚠️ 项目里**有 `CLAUDE.md` 就不读 `AGENTS.md`** ⇒ 必须保留那座桥） |
| Codex 等原生读 `AGENTS.md` 的 | 直接读本文件（⚠️ **根指令文件有 32 KiB 静默截断** ⇒ 长细节外移） |
| Cursor / Copilot / Gemini CLI 等 | 各自的规则文件**只放指针**（`.cursor/rules/*.mdc`、`.github/copilot-instructions.md`），⛔ **不复制正文** |
{end}
"""

CLAUDE_BRIDGE = """# {proj} · Claude Code 接入口

@AGENTS.md

---

> ⭐ **本文件只是桥，⛔ 不是项目指引的第二份正文。**
>
> 项目指令的**唯一真源 = `AGENTS.md`**（工具中立）。上面那行 `@AGENTS.md` 是 import：Claude Code 会把它
> **展开**进上下文，效果等于读完 `AGENTS.md` 全文。
>
> ⚠️ **为什么必须有这座桥**：Claude Code 对 `AGENTS.md` 是**回退**语义 —— **项目里存在 `CLAUDE.md`，
> 它就不读 `AGENTS.md`**。⇒ 删掉这座桥，Claude Code 会**静默失去全部项目指引**。
>
> ⇒ **改项目指引请改 `AGENTS.md`**；本文件只在「接入方式」变化时才动。
> ⛔ 把 `AGENTS.md` 的正文粘到这里 = 制造第二份真源，两处必漂。
"""


def planned(root: Path, groups: list[str]) -> tuple[list[tuple[str, Path, str]], list[str]]:
    """→ (动作, 落点, 内容)；`内容` 为 `"@copy:<源>"` 表示拷贝。⛔ 不落盘。"""
    coop = root / "coop"
    acts: list[tuple[str, Path, str]] = []
    notes: list[str] = []
    for f in COPY:
        acts.append(("copy", coop / f, f"@copy:{KIT / f}"))
    for f in COPY_TOOLS:
        acts.append(("copy", coop / "tools" / f, f"@copy:{KIT / 'tools' / f}"))
    acts.append(("mkdir", coop / C.SESSIONS_DIR / C.SESSIONS_TMP, ""))
    for g in groups:
        d = coop / g
        acts.append(("new", d / "GOAL.md", GOAL_TPL.format(g=g)))
        acts.append(("new", d / "TODO.md", TODO_TPL.format(g=g)))
        acts.append(("new", d / "WORKLOG.md", WORKLOG_TPL.format(g=g)))
    agents = root / "AGENTS.md"
    if not agents.exists():
        acts.append(("new", agents, f"@copy:{KIT / 'AGENTS.template.md'}"))
    else:
        body = agents.read_text(encoding="utf-8")
        if BEGIN in body or END in body:
            notes.append(f"跳过（已接）：{agents}")
        else:
            # ⚠️ 2026-10-01 现读订正：原用 `.format(begin=…, end=…)`，而模板正文里有一处**字面花括号**
            # `coop/sessions/<会话id>/{inbox,read}/` ⇒ `str.format` 会在那里抛 `KeyError: 'inbox,read'`。
            # 复现（改前实测）：`python3 coop/tools/coop_init.py --root <已有 AGENTS.md 且无标记的仓> --groups g1`
            # ⇒ Traceback … line 217 … KeyError: 'inbox,read'（即**本工具的主用例**：给已有 AGENTS.md 的项目补协议段）。
            # 判据（能为假）：同一个目标仓再跑一次 ⇒ 不再抛 KeyError、且印出 `append …/AGENTS.md` 动作。
            acts.append(("append", agents, AGENTS_TAIL.replace("{begin}", BEGIN).replace("{end}", END)))
    claude = root / "CLAUDE.md"
    if not claude.exists():
        acts.append(("new", claude, CLAUDE_BRIDGE.format(proj=root.name)))
    else:
        body = claude.read_text(encoding="utf-8")
        if "@AGENTS.md" in body:
            notes.append(f"跳过（桥已在）：{claude}")
        else:
            notes.append(f"⚠️ 手工处置：{claude} 已存在且**不含 `@AGENTS.md`** —— "
                         f"Claude Code 会因此**不读 `AGENTS.md`**；本工具⛔ 不自动改既有件，"
                         f"请自行删掉它、或只在其中加一行 `@AGENTS.md`（二选一）")
    return acts, notes


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="在目标项目落地协作骨架 v2（默认 dry-run）")
    ap.add_argument("--root", required=True, help="目标项目根")
    ap.add_argument("--groups", required=True, help="组名，逗号分隔，如 `core,api`")
    ap.add_argument("--exec", action="store_true", help="⛔ 默认 dry-run；显式给 `--exec` 才真写")
    ap.add_argument("--force", action="store_true", help="覆盖**本工具建的**骨架件（⛔ 不覆盖 AGENTS.md / CLAUDE.md）")
    args = ap.parse_args(argv)

    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"⛔ --root 不是目录：{root}", file=sys.stderr)
        return 2
    groups = [g.strip() for g in args.groups.split(",") if g.strip()]
    if not groups:
        print("⛔ --groups 为空（例：`--groups core,api`）", file=sys.stderr)
        return 2
    for g in groups:
        try:
            C.sanitize(g)
        except ValueError as exc:
            print(f"⛔ {exc}", file=sys.stderr)
            return 2
    if not (KIT / "PROTOCOL.md").is_file():
        print(f"⛔ 套件不完整：{KIT / 'PROTOCOL.md'} 不存在（本工具须与 PROTOCOL.md 同套件）", file=sys.stderr)
        return 2

    acts, notes = planned(root, groups)
    print(f"root = {root}\n组 = {', '.join(groups)}\n"
          f"模式 = {'真写' if args.exec else 'dry-run（⛔ 什么都没写；加 `--exec` 才落盘）'}\n")
    n_new = n_skip = n_append = 0
    for kind, path, content in acts:
        rel = path.relative_to(root) if str(path).startswith(str(root)) else path
        if kind == "mkdir":
            if args.exec:
                path.mkdir(parents=True, exist_ok=True)
            print(f"[目录] {rel}/")
            continue
        if kind == "append":
            if args.exec:
                with open(path, "a", encoding="utf-8") as f:
                    f.write(content)
            print(f"[追加] {rel}（只追加协作协议段，⛔ 不改既有正文）")
            n_append += 1
            continue
        existed = path.exists()          # ⚠️ 先记，⛔ 别写完之后再判（那样「新建」永远印成「覆盖」）
        if existed and not args.force:
            print(f"[跳过·已存在] {rel}")
            n_skip += 1
            continue
        if args.exec:
            path.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, str) and content.startswith("@copy:"):
                shutil.copyfile(content[6:], path)
            else:
                path.write_text(content, encoding="utf-8")
        print(f"[{'覆盖' if existed else '新建'}] {rel}")
        n_new += 1
    for n in notes:
        print(n)
    print(f"\n合计：新建/覆盖 {n_new} · 追加 {n_append} · 跳过 {n_skip}")
    if not args.exec:
        print("⛔ 以上是 dry-run 计划，盘上**未改动**。")
    else:
        rd = root / "AGENTS.md"
        n = rd.stat().st_size if rd.is_file() else 0
        print(f"根指令文件预算读数：AGENTS.md = {n} 字节 / {C.ROOT_DOC_BUDGET}"
              f"（Codex `project_doc_max_bytes` 默认 32768）"
              + ("　⚠️ **超出 ⇒ 尾部静默截断**：长细节必须外移到 `docs/`" if n > C.ROOT_DOC_BUDGET
                 else "　✅ 在预算内"))
    print(f"下一步：`python3 {root / 'coop' / 'tools' / 'progress.py'} --verbose`"
          f"（此刻应全是 `open`；无条目会印 `⚠️ 无条目`，⛔ 那不是「已完成」）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
