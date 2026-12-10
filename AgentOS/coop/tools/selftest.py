#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自检 · 一条命令直跑，**印读数**，`rc=0` 才算过。

    cd agent-coop && python3 tools/selftest.py

⭐ **本件是承重判据，每条都必须能失败**（⛔ 不接受「应该能跑」）：

    正控①  `hb` **未**过期的认领   ⇒  ⛔ 不得被回收
    负控①  `hb` 过期的认领          ⇒  回收成功 ＋ `gen` 递增 ＋ 日志**多一行**
    正控①  两个会话并发认领同一任务 ⇒  仅一个获租，另一个状态拒绝
    负控②  拿**旧 `gen`** 去写      ⇒  **被拒**（被掐断后复活的僵尸会话写件一律拒收）
    正控②  邮箱一消息一文件         ⇒  N 个并发写者投递后消息数 = N（**不丢不并**）
    正控③  N 个并发写者各投 1 条    ⇒  条目数 = N，发件人互不相同（与正控②同一处读数）
    负控③  往**别人** `read/` 写    ⇒  被拒，且**无任何文件被移动**
    负控④  `type` 写**闭集外**      ⇒  报错，且**盘上不留半条消息**（`sessions/tmp/` 也不留）
    正控④  **未**超 TTL 的未读信    ⇒  回收器**不得**动它（⛔ 不许假回收）
    正控⑤  仅填任务 ID 与目标     ⇒  可建；可选登记字段省略不阻塞
    负控⑥  显式 VERDICT 的**产出者自审**  ⇒ **被拒**（除非明确降级）
    正控⑤  同一会话持**多角色**（N=1）⇒ **能推进**（降级为显式标注，⛔ 不是卡死）
    正控⑥  `group-new` 一次建一个        ⇒  建成、三件齐全（⭐ 组由活产生）
    负控⑦  0 条目的**空组**              ⇒  `doctor` **必须报出**（⛔ 不静默留编制残骸）
    负控⑧  组重名再建                    ⇒  被拒，且**不动**已建的那三件
    负控⑨  组名非法                      ⇒  被拒、不留目录
    正控⑩  纯 `builder` 建组             ⇒  角色不同不阻断（组完整创建）
    负控⑪  判决的负控行**含后续冒号**    ⇒  落库 `negctl` = **整条命令**（⛔ 不是最后一个冒号之后的尾巴）
    负控⑫  判决里**只有声明行**（`- **负控插件**：…`）⇒  `close` **拒收**（声明 ≠ 读数）；声明行在前时 ⇒ `negctl` 取的是**判据行**
    负控⑫  `session-new` 只登记自己      ⇒  不清理/移动其他会话及邮箱
    正控⑬  无 VERDICT 的任务可直接收口   ⇒  进度单列未验证，不计作验证 PASS
    负控㉒  `reopen` 一个**本就 `open`** 的条目 ⇒ 拒（⛔ 从前照印一行「✅ → open」＝假转换）
    负控㉓  **非持有者** `reopen` 一个**在途**件 ⇒ 拒，且那条**租约一分没动**（⛔ 从前被静默抹掉）
    负控㉔  被封的条目走 `reopen`          ⇒  拒，`blocked_by` 原样保留（⛔ 别绕过 `unblock` 的留痕）
    正控⑬  `reopen` 的定义域之内           ⇒  `review` 件与 `#void` 件**都能**退回，角色不同不阻断
    正控㉕  纯 `builder` 会话翻 `reopen`    ⇒  `review` 条目成功退回
    负控㉖  `--dep` 指向**别的组**的既有 ID  ⇒  拒建，且理由**点名那个组**（⛔ 不是「不存在」）
    正控⑭  前置是 `#void`                  ⇒  **放行**（作废算收口）但输出**点名「前提从未交付」**
    正控⑮  组归档 `archive`（§9.6）        ⇒  dry-run **不动盘** → `--exec` **整组搬**进 `archive/`、
                                              日志与判决件**一件未删**、索引一行一条已解决任务、
                                              ⭐⭐ **搬前搬后 L1/L2 逐位不变**（只搬目录不移账）、幂等
    正控⑯  建组时**报**组堆积数            ⇒  点名要搬的组，但 ⭐ **一个字节都不动盘**（两读并列处的自决）
    负控㉗  往**已归档**的组写（`new`/`claim`/`renew`）⇒ 拒（`rc=4`），归档区**逐位未变**
    负控㉘  `group-new` 用**已归档**的组名 / 顶层保留名 `archive` ⇒ 拒（`rc=2`；⛔ 同名两目录会静默互相覆盖）
    负控㉚  `close --verdict` 的**基准**            ⇒  裸名（件在组目录里）**必须命中**（⛔ 修复前按 CWD 解析 ⇒ 误报「缺判决件」`rc=7`）；
                                                        反向：组目录里没有的裸名**仍须拒** `rc=7`，且理由**点名基准**与解析出的绝对路径

另加五项**附加控制**：态只认日志（手写 `closed` 不算数）· 组级终止条件两向 · 邮箱 GC 的
活性正控 · 无 coop 目录 ⇒ `rc=2` · **残留控制**（跑完套件目录逐位未变）。
    负控㉛  `tree_sig` 的**量程**                  ⇒  运行时路径（顶层 `SESSION.log`、`coop/<组>/{LEASE.log,TODO.md,WORKLOG.md,VERDICT-*.md}`、
                                                        `sessions/`、`__pycache__`）改动**签名不变**（⛔ 否则别的会话一认领就把**正在跑**的自测打红，红不可归因）；
                                                        ⭐ **反向**：`PROTOCOL.md`／`tools/*.py`／`<组>/GOAL.md`／`archive/**` 改动**签名必须变**（⛔ 证明没被排空）
⚠️ 正控⑮ 那条承重判据（搬前搬后读数逐位不变）已做**反向自证**：把 `cooplib.py::list_groups`
   的归档区枚举**消融**掉再跑 ⇒ L1 `2→1`、L2 `2→1`、`done` 从组键里消失（＝那条判据**能为假**）。

⛔ 只用 `tempfile.TemporaryDirectory()`（跑完自动清），⛔ 不写 `/tmp` 固定路径。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import coop as Coop

COOP, PROGRESS, INIT = HERE / "coop.py", HERE / "progress.py", HERE / "coop_init.py"
KIT = HERE.parent
N_SENDERS = 8

DEF = {"title": None, "goal": None, "cmd": ['python3 -c "print(1)"'],
       "expect": "1", "boundary": "⛔ 不碰 docs/ 以外的路径", "consumer": "进度条与复核者",
       "dep": "none", "ttl": 30.0,
       "doc": "coop/PROTOCOL.md::§3.1 文档先行的机器形态"}

FAILS: list[str] = []
READINGS: list[str] = []


def check(label: str, got, want, note: str = "") -> None:
    ok = got == want
    READINGS.append(f"   {'✅' if ok else '⛔'} {label}：现读 = {got!r}　期望 = {want!r}"
                    + (f"　（{note}）" if note else ""))
    if not ok:
        FAILS.append(f"{label}：现读 {got!r} ≠ 期望 {want!r}")


def run(root: Path, *args: str) -> tuple[int, str]:
    p = subprocess.run([sys.executable, str(COOP), "--root", str(root), *args],
                       capture_output=True, text=True)
    return p.returncode, (p.stdout + p.stderr).strip()


def race_claim(root: Path, group: str, item: str, bys: tuple[str, str]) -> list[int]:
    procs = [subprocess.Popen(
        [sys.executable, str(COOP), "--root", str(root), "claim", "--group", group,
         "--id", item, "--by", by], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        for by in bys]
    for p in procs:
        p.communicate()
    return [p.returncode for p in procs]


def race_reclaim_take(root: Path, group: str, item: str, bys: tuple[str, str]) -> list[int]:
    procs = [subprocess.Popen(
        [sys.executable, str(COOP), "--root", str(root), "reclaim", "--group", group,
         "--id", item, "--by", by, "--take"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for by in bys]
    for p in procs:
        p.communicate()
    return [p.returncode for p in procs]


def run_json(root: Path, *args: str) -> tuple[int, str]:
    """⚠️ `--json` 是**顶层**开关：必须排在子命令**之前**（排后面 argparse 直接报错）。"""
    p = subprocess.run([sys.executable, str(COOP), "--root", str(root), "--json", *args],
                       capture_output=True, text=True)
    return p.returncode, (p.stdout + p.stderr).strip()


def prog(root: Path, *args: str) -> tuple[int, dict | None, str]:
    p = subprocess.run([sys.executable, str(PROGRESS), "--root", str(root), "--json", *args],
                       capture_output=True, text=True)
    try:
        return p.returncode, json.loads(p.stdout), (p.stdout + p.stderr).strip()
    except json.JSONDecodeError:
        return p.returncode, None, (p.stdout + p.stderr).strip()


def gdir(root: Path, g: str) -> Path:
    return root / "coop" / g


def raw_log(root: Path, g: str) -> list[str]:
    f = gdir(root, g) / "LEASE.log"
    return [l for l in f.read_text(encoding="utf-8").splitlines() if l.strip()] if f.is_file() else []


def ops(root: Path, g: str) -> list[str]:
    return [json.loads(l).get("op", "?") for l in raw_log(root, g)]


def status(root: Path, g: str) -> dict:
    rc, o = run_json(root, "status", "--group", g)
    if rc != 0:
        FAILS.append(f"status 失败（rc={rc}）：{o}")
        return {"entries": {}}
    return json.loads(o)["groups"][g]


def boot(root: Path, groups: str) -> None:
    root.mkdir(parents=True, exist_ok=True)
    p = subprocess.run([sys.executable, str(INIT), "--root", str(root), "--groups", groups,
                        "--exec"], capture_output=True, text=True)
    if p.returncode != 0:
        FAILS.append(f"coop_init 失败：{p.stdout}{p.stderr}")


def new_task(root: Path, gid: str, by: str, group: str, **kw) -> tuple[int, str]:
    minimal = kw.pop("minimal", False)
    d = dict(DEF)
    d.update(kw)
    args = ["new", "--by", by, "--group", group, "--id", gid, "--title", d["title"] or gid,
            "--goal", d["goal"] or f"{gid}：把 X 改成 Y 并留读数"]
    if not minimal:
        args += ["--expect", d["expect"], "--boundary", d["boundary"], "--consumer", d["consumer"],
                 "--dep", d["dep"], "--ttl-min-task", str(d["ttl"])]
    if not minimal and d.get("doc") is not None:
        args += ["--doc", d["doc"]]
    if not minimal:
        for c in (d["cmd"] if isinstance(d["cmd"], (list, tuple)) else [d["cmd"]]):
            args += ["--cmd", c]
    return run(root, *args)


#: **运行时**顶层件：任何会话起/收都会写它 ⇒ 算进量程 = 把「别的会话在干活」读成「套件留了残留」。
_RUNTIME_TOPLEVEL = ("SESSION.log",)
#: **运行时**顶层目录：`checkpoint put` / `handoff-register` 也各写各的 ⇒ 与 `sessions/` 同族。
#: ⚠️ 它们是 `BUG-224` 收口之后才有的能力，当时那份排除集里没有 ⇒ 别的会话存一次检查点就打红。
_RUNTIME_DIRS = ("sessions", "checkpoints", "handoffs")
#: **运行时**组内件：认领 / 续约 / 收口 / 记判决都会写 ⇒ 同上（`BUG-224` 的阻塞物栏逐字列的候选）。
_RUNTIME_GROUP_FILES = ("LEASE.log", "TODO.md", "WORKLOG.md")


def _is_runtime_path(d: Path, p: Path) -> bool:
    """该路径是否**活会话的运行时路径**（⛔ 不是被检的工具/协议文本）。

    ⚠️ 判据射程自陈 = 「**套件**跑完目录逐位未变」；而量程从前是**整个 `coop/`**
    ⇒ 别的会话一认领就把它打红，而这条红**不可归因**给被检改动（`BUG-224`／`GAP-SICP-009`）。
    ⛔ 本函数**不排空**这条控制：`coop/tools/*.py`、`coop/PROTOCOL.md`、`coop/<组>/GOAL.md`
    与 `coop/archive/**` **一律仍在量程内**（见 `负控㉛` 的反向支）。
    """
    parts = p.relative_to(d).parts
    if "__pycache__" in parts or any(part in _RUNTIME_DIRS for part in parts):
        return True
    if len(parts) == 1:
        return parts[0] in _RUNTIME_TOPLEVEL
    if len(parts) == 2:                       # `coop/<组>/<件>`
        name = parts[1]
        return name in _RUNTIME_GROUP_FILES or (
            name.startswith("VERDICT-") and name.endswith(".md"))
    return False


def tree_sig(d: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(d.rglob("*")):
        # ⛔ 排除**运行时**路径：`__pycache__`（解释器缓存）／`sessions/`（会话邮箱）／
        #    `SESSION.log`／`coop/<组>/{LEASE.log,TODO.md,WORKLOG.md,VERDICT-*.md}`。
        #    ⚠️ `sessions/` 那次是实测被 `andy-f9` 一封 handoff 打红才补的；同族的其余运行时
        #    路径直到 `BUG-224` 才一起排（此前只排了一半 ⇒ 红仍不可归因）。
        if _is_runtime_path(d, p):
            continue
        h.update(str(p.relative_to(d)).encode())
        h.update(b"\0")
        if p.is_file():
            h.update(hashlib.sha256(p.read_bytes()).hexdigest().encode())
        h.update(b"\1")
    return h.hexdigest()


def main() -> int:
    try:
        _run_all()
    except Exception:                                  # ⛔ 异常也要把已拿到的读数列出来
        import traceback
        traceback.print_exc()
        FAILS.append("自测中途抛异常（见上面的 traceback）")
    print("— 逐字读数 —")
    print("\n".join(READINGS))
    if FAILS:
        print(f"\n⛔ 自测失败（{len(FAILS)} 项）：")
        for f in FAILS:
            print(f"   - {f}")
        return 1
    # ⚠️ ⛔ 不复述「正控 N ＋ 负控 M」：那是一处**手写的自报**，每加一条控制就静默过期。
    #    真读数 = 下面这个数（现数 ⇒ 不会漂）。
    print(f"\n✅ 自测通过：共 {len(READINGS)} 条逐字读数全过")
    return 0


def _run_all() -> None:
    kit_before = tree_sig(KIT)
    with tempfile.TemporaryDirectory(prefix="coop-selftest-") as tmp:
        base = Path(tmp)
        p1, p2, p3, p4 = base / "p1", base / "p2", base / "p3", base / "p4"
        p4.mkdir()
        subprocess.run(["git", "-C", str(p4), "init", "-q"], check=True)
        (p4 / "source.txt").write_text("baseline\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(p4), "add", "source.txt"], check=True)
        subprocess.run(["git", "-C", str(p4), "-c", "user.name=Selftest",
                        "-c", "user.email=selftest@example.invalid", "commit", "-qm", "baseline"],
                       check=True)
        boot(p4, "cp")
        A, B = "alice-a1b2", "bob-c3d4"
        cc_sid = "123e4567-e89b-12d3-a456-426614174000"
        check("正控 Claude Code UUID session_id 可登记为 coop 会话",
              (run(p4, "session-new", "--name", "claude-code", "--sid", cc_sid)[0],
               (p4 / "coop/sessions" / cc_sid / "CARD.md").is_file()), (0, True))

        # 检查点独立于 sessions/<sid>/，身份显式提供且不可路径穿越。
        cp = {
            "goal": "完成 coop checkpoint 接线",
            "scope": "coop/tools/",
            "completed": ["定义持久化格式"],
            "remaining": ["运行聚焦验证"],
            "decisions": ["session_id 保持原样"],
            "touched_paths": ["coop/tools/cooplib.py"],
            "verification": [],
            "next_prompt": "运行 coop 自测并记录实际结果。",
            "mission_id": "AGOS-MIS-0002",
            "task_id": "AGOS-TSK-0003",
            "evidence": ["EV-AGOS-TSK-0003"],
        }
        check("正控 检查点显式写入后自动绑定 Git 状态与 Mission/Task",
              run(p4, "checkpoint", "put", "--session-id", cc_sid,
                  "--mission-id", "AGOS-MIS-0002", "--task-id", "AGOS-TSK-0003",
                  "--document", json.dumps(cp))[0], 0)
        check("负控 缺恢复必需字段的 checkpoint 被拒",
              run(p4, "checkpoint", "put", "--session-id", "missing-fields",
                  "--document", json.dumps({"goal": "incomplete"}))[0], 2)
        rc_cp_get, out_cp_get = run(p4, "checkpoint", "get", "--session-id", cc_sid)
        check("正控 checkpoint get 命令成功", rc_cp_get, 0)
        got = json.loads(out_cp_get) if rc_cp_get == 0 else {}
        check("正控 检查点内容原样恢复", got["document"], cp)
        rc_cp_list, out_cp_list = run(p4, "checkpoint", "list", "--limit", "10")
        listed = json.loads(out_cp_list) if rc_cp_list == 0 else []
        check("正控 新 session 可发现旧 session_id / Mission / Task 检查点摘要",
              (rc_cp_list, listed[0]["session_id"], listed[0]["next_prompt"],
               listed[0].get("mission_id"), listed[0].get("task_id"),
               listed[0].get("source_state")),
              (0, cc_sid, cp["next_prompt"], cp["mission_id"], cp["task_id"], "KNOWN"))
        recheck = got.get("revalidation", {})
        check("正控 接手时自动核对 HEAD 与工作区，并要求重读 Mission/Task/Evidence",
              (recheck.get("code_state"), recheck.get("mission_id"),
               recheck.get("task_id"), recheck.get("mission_task_state")),
              ("MATCH", cp["mission_id"], cp["task_id"], "RECHECK_REQUIRED"))
        source_before = (p4 / "source.txt").read_text(encoding="utf-8")
        (p4 / "source.txt").write_text(source_before + "changed\n", encoding="utf-8")
        drifted = json.loads(run(p4, "checkpoint", "get", "--session-id", cc_sid)[1])
        check("负控 接手后 tracked 源码变化会被标成 DRIFT",
              drifted["revalidation"]["code_state"], "DRIFT")
        (p4 / "new-untracked.txt").write_text("new file\n", encoding="utf-8")
        drifted = json.loads(run(p4, "checkpoint", "get", "--session-id", cc_sid)[1])
        check("负控 接手后新增 untracked 文件也会被标成 DRIFT",
              drifted["revalidation"]["code_state"], "DRIFT")
        resumed_sid = "223e4567-e89b-12d3-a456-426614174001"
        resumed_cp = {**cp, "resumed_from_session_id": cc_sid}
        check("正控 续接 checkpoint 校验并列出来源 session_id",
              (run(p4, "checkpoint", "put", "--session-id", resumed_sid,
                   "--document", json.dumps(resumed_cp))[0],
               json.loads(run(p4, "checkpoint", "list")[1])[0].get("resumed_from_session_id")),
              (0, cc_sid))
        check("负控 非法 resumed_from_session_id 被拒",
              run(p4, "checkpoint", "put", "--session-id", "bad-resume",
                  "--document", json.dumps({**cp, "resumed_from_session_id": "../escape"}))[0], 2)
        check("负控 session_id 路径穿越被拒且不写出目录",
              run(p4, "checkpoint", "put", "--session-id", "../escape",
                  "--document", "{}")[0], 2)
        cpfile = p4 / "coop/checkpoints" / (hashlib.sha256(cc_sid.encode()).hexdigest() + ".json")
        old = time.time() - 40 * 86400
        os.utime(cpfile, (old, old))
        check("正控 同 session 的过期 checkpoint 不再恢复",
              (run(p4, "checkpoint", "get", "--session-id", cc_sid)[1].strip(),
               [item["session_id"] for item in json.loads(run(p4, "checkpoint", "list")[1])]),
              ("null", [resumed_sid]))
        check("正控 checkpoint GC 默认 dry-run 列出过期件且保留源文件",
              (run(p4, "gc")[0], cpfile.exists()), (0, True))
        check("正控 checkpoint GC --exec 删除严格命名的过期文件",
              (run(p4, "gc", "--exec")[0], cpfile.exists()), (0, False))
        rc_cp_empty, out_cp_empty = run(p4, "checkpoint", "list")
        check("正控 GC 删除过期 checkpoint 后只保留未过期续接记录",
              (rc_cp_empty, [item["session_id"] for item in json.loads(out_cp_empty)]),
              (0, [resumed_sid]))
        handoff = p4 / "HANDOFF-selftest.md"
        handoff.write_text("registered handoff\n", encoding="utf-8")
        rc_handoff, handoff_out = run(p4, "handoff-register", "--path", handoff.name,
                                      "--session-id", "claude-session_123",
                                      "--expires-at", "2000-01-01T00:00:00Z")
        check("正控 handoff 显式登记后原子移入 coop 托管区并打印消费路径",
              (rc_handoff, handoff.exists(), "coop/handoffs/documents/" in handoff_out), (0, False, True))
        managed_handoff = next((p4 / "coop/handoffs/documents").glob("*.md"))
        check("正控 托管路径内容可供后续 workflow 读取",
              managed_handoff.read_text(encoding="utf-8"), "registered handoff\n")
        check("正控 handoff dry-run 列出到期登记但不删除托管件",
              (run(p4, "gc")[0], managed_handoff.exists()), (0, True))
        check("正控 handoff --exec 删除 workflow 实际消费的托管件",
              (run(p4, "gc", "--exec")[0], handoff.exists(), managed_handoff.exists()), (0, False, False))
        interrupted = p4 / "HANDOFF-interrupted.md"
        interrupted.write_text("survive interrupted registration\\n", encoding="utf-8")
        original_atomic_write = Coop.C.atomic_write
        def interrupt_before_manifest(path, text):
            raise OSError("injected kill window before manifest publication")
        Coop.C.atomic_write = interrupt_before_manifest
        try:
            try:
                Coop.C.register_handoff(p4 / "coop", p4, interrupted.name,
                                        "claude-session_123", "2000-01-01T00:00:00Z")
            except OSError:
                pass
        finally:
            Coop.C.atomic_write = original_atomic_write
        interrupted_key = hashlib.sha256(interrupted.name.encode()).hexdigest()
        interrupted_managed = p4 / "coop/handoffs/documents" / f"{interrupted_key}.md"
        check("负控 manifest 持久化前中断保留原件及可重试托管副本",
              (interrupted.exists(), interrupted_managed.read_text(encoding="utf-8"),
               (p4 / "coop/handoffs" / f"{interrupted_key}.json").exists()),
              (True, "survive interrupted registration\\n", False))
        check("正控 重试登记可恢复相同内容的托管孤儿",
              (Coop.C.register_handoff(p4 / "coop", p4, interrupted.name,
                                       "claude-session_123", "2000-01-01T00:00:00Z") == interrupted_managed,
               interrupted.exists(), (p4 / "coop/handoffs" / f"{interrupted_key}.json").exists()),
              (True, False, True))
        check("正控 已完成登记的重试幂等返回托管路径",
              Coop.C.register_handoff(p4 / "coop", p4, interrupted.name,
                                      "claude-session_123", "2000-01-01T00:00:00Z") == interrupted_managed,
              True)
        after_manifest = p4 / "HANDOFF-after-manifest.md"
        after_manifest.write_text("manifest durable before source unlink\\n", encoding="utf-8")
        original_atomic_write = Coop.C.atomic_write

        def interrupt_after_manifest(path, text):
            original_atomic_write(path, text)
            raise SystemExit("injected kill window after manifest publication")

        Coop.C.atomic_write = interrupt_after_manifest
        try:
            try:
                Coop.C.register_handoff(p4 / "coop", p4, after_manifest.name,
                                        "claude-session_123", "2000-01-01T00:00:00Z")
            except SystemExit:
                pass
        finally:
            Coop.C.atomic_write = original_atomic_write
        after_manifest_key = hashlib.sha256(after_manifest.name.encode()).hexdigest()
        after_manifest_copy = p4 / "coop/handoffs/documents" / f"{after_manifest_key}.md"
        after_manifest_entry = p4 / "coop/handoffs" / f"{after_manifest_key}.json"
        check("负控 manifest 已落盘但进程中断仍保留根原件",
              (after_manifest.exists(), after_manifest_copy.read_text(encoding="utf-8"),
               after_manifest_entry.exists()),
              (True, "manifest durable before source unlink\\n", True))
        check("正控 重试完成 manifest 后未完成的 source 移除",
              (Coop.C.register_handoff(p4 / "coop", p4, after_manifest.name,
                                       "claude-session_123", "2000-01-01T00:00:00Z") == after_manifest_copy,
               after_manifest.exists()),
              (True, False))
        check("正控 manifest 已登记且根源已移除时重试幂等",
              Coop.C.register_handoff(p4 / "coop", p4, after_manifest.name,
                                      "claude-session_123", "2000-01-01T00:00:00Z") == after_manifest_copy,
              True)
        after_manifest.write_text("different source content\\n", encoding="utf-8")
        conflict_preserved = False
        try:
            Coop.C.register_handoff(p4 / "coop", p4, after_manifest.name,
                                    "claude-session_123", "2000-01-01T00:00:00Z")
        except ValueError as exc:
            conflict_preserved = "conflicts" in str(exc)
        check("负控 已登记路径出现不同根内容时拒绝并保留根原件",
              (conflict_preserved, after_manifest.exists(),
               after_manifest_copy.read_text(encoding="utf-8")),
              (True, True, "manifest durable before source unlink\\n"))
        changed = p4 / "HANDOFF-changed.md"
        changed.write_text("before\n", encoding="utf-8")
        check("前置 changed handoff 登记成功",
              run(p4, "handoff-register", "--path", changed.name, "--session-id", "claude-session_123",
                  "--expires-at", "2000-01-01T00:00:00Z")[0], 0)
        changed_copy = next((p4 / "coop/handoffs/documents").glob("*.md"))
        changed_copy.write_text("tampered\n", encoding="utf-8")
        check("负控 托管 handoff 内容变化则 GC 保留该文件且不重建根原件",
              (run(p4, "gc", "--exec")[0], changed.exists(), changed_copy.exists()), (0, False, True))
        malformed = p4 / "HANDOFF-malformed-expiry.md"
        malformed.write_text("preserve malformed manifest\n", encoding="utf-8")
        check("前置 非有限过期时间 handoff 登记成功",
              run(p4, "handoff-register", "--path", malformed.name, "--session-id", "claude-session_123",
                  "--expires-at", "2000-01-01T00:00:00Z")[0], 0)
        manifest = next(p for p in (p4 / "coop/handoffs").glob("*.json")
                        if json.loads(p.read_text(encoding="utf-8"))["name"] == malformed.name)
        manifest_data = json.loads(manifest.read_text(encoding="utf-8"))
        manifest_data["expires_at"] = "NaN"
        manifest.write_text(json.dumps(manifest_data), encoding="utf-8")
        malformed_copy = p4 / "coop/handoffs/documents" / manifest_data["stored_name"]
        check("负控 非有限 expires_at 的 handoff GC 跳过且保留托管件",
              (run(p4, "gc", "--exec")[0], malformed_copy.exists()), (0, True))
        race = p4 / "HANDOFF-race.md"
        race.write_text("preserve raced manifest\n", encoding="utf-8")
        check("前置 竞态 handoff 登记成功",
              run(p4, "handoff-register", "--path", race.name, "--session-id", "claude-session_123",
                  "--expires-at", "2000-01-01T00:00:00Z")[0], 0)
        race_manifest = next(p for p in (p4 / "coop/handoffs").glob("*.json")
                             if json.loads(p.read_text(encoding="utf-8"))["name"] == race.name)
        race_ctx = Coop.Ctx(argparse.Namespace(root=str(p4), ttl_min=None, json=False))
        race_args = argparse.Namespace(checkpoint_ttl_days=Coop.C.DEFAULT_CHECKPOINT_TTL_DAYS,
                                       tmp_ttl_min=Coop.C.DEFAULT_TMP_TTL_MIN,
                                       overdue_ttl_min=Coop.C.DEFAULT_OVERDUE_TTL_MIN,
                                       read_ttl_days=Coop.C.DEFAULT_READ_TTL_DAYS)
        race_plan = [item for item in Coop.gc_plan(race_ctx, race_args) if item[0] == "drop-handoff"]
        race_data = json.loads(race_manifest.read_text(encoding="utf-8"))
        race_copy = p4 / "coop/handoffs/documents" / race_data["stored_name"]
        race_data.pop("name")
        race_manifest.write_text(json.dumps(race_data), encoding="utf-8")
        check("负控 GC 计划后清单缺 name ⇒ 安全跳过且不崩溃",
              (Coop.gc_apply(race_ctx, race_plan), race_copy.exists()), (1, True))
        check("负控 非 HANDOFF 路径不得登记",
              run(p4, "handoff-register", "--path", "README.md", "--session-id", "claude-session_123",
                  "--expires-at", "2000-01-01T00:00:00Z")[0], 2)

        # ══ 夹具 ══════════════════════════════════════════════════════════════════════
        for p, groups in ((p1, "core,api"), (p2, "core"), (p3, "web")):
            boot(p, groups)
        check("夹具 coop_init 落成 5 件工具",
              sorted(x.name for x in (p1 / "coop/tools").glob("*.py")),
              ["coop.py", "coop_init.py", "cooplib.py", "progress.py", "selftest.py"])
        check("夹具 部署副本与套件逐字节相同",
              all((p1 / "coop/tools" / f).read_bytes() == (HERE / f).read_bytes()
                  for f in ("coop.py", "cooplib.py", "progress.py")), True)
        for p in (p1, p3):
            for n, s, roles in (("alice", A, "orchestrator,builder,verifier"),
                                ("bob", B, "builder")):
                rc, o = run(p, "session-new", "--name", n, "--sid", s, "--roles", roles)
                check(f"夹具 会话 {s} 建立（rc）", rc, 0)
        check("夹具 纯 builder 会话建立（rc）",
              run(p1, "session-new", "--name", "carol", "--sid", "carol-e5f6",
                  "--roles", "builder")[0], 0)

        # ══ 正控⑥ / 负控⑦–⑩：组由活产生（⛔ 不预置清单）═════════════════════════════
        # 此刻 p1 的 `core` / `api` 都还没条目 ⇒ `doctor` 必须把这两个空组报出来。
        check("负控⑦ 空组必被 doctor 报出（此刻夹具的 2 个组都空）",
              run(p1, "doctor")[1].count("[空组]"), 2)
        check("正控⑥ 纯 builder 用 group-new 建一个组 ⇒ 角色不同不阻断",
              run(p1, "group-new", "--name", "gamma", "--by", "carol-e5f6")[0], 0)
        check("正控⑥ 建出的组三件齐全",
              sorted(x.name for x in gdir(p1, "gamma").glob("*.md")),
              ["GOAL.md", "TODO.md", "WORKLOG.md"])
        check("负控⑧ 重名再建 ⇒ 拒（rc）", run(p1, "group-new", "--name", "gamma", "--by", A)[0], 2)
        check("负控⑧ 被拒**没有**动盘上已建的那三件",
              sorted(x.name for x in gdir(p1, "gamma").glob("*.md")),
              ["GOAL.md", "TODO.md", "WORKLOG.md"])
        check("负控⑨ 组名非法 ⇒ 拒（rc）",
              run(p1, "group-new", "--name", "bad name", "--by", A)[0], 2)
        check("负控⑨ 被拒**没有**留下目录", (p1 / "coop" / "bad name").exists(), False)
        # ⭐ 反向自证：给 `gamma` 落一条条目 ⇒ 空组数必须从 3 降回 2（判据**能为假**）
        check("最小字段（仅 ID 与目标、无 doc）可创建 gamma 条目",
              new_task(p1, "gamma-001", A, "gamma", minimal=True)[0], 0)
        check("反向自证 gamma 不再是空组（空组 3 → 2）",
              run(p1, "doctor")[1].count("[空组]"), 2)

        # ══ 负控⑤：创建任务缺一项 ⇒ 拒建，且不留痕 ═══════════════════════════════════
        check("正控（前置）纯 builder 创建 6 项齐 ⇒ 不因角色不同被拒",
              new_task(p1, "core-001", "carol-e5f6", "core")[0], 0)
        st = status(p1, "core")
        check("核心任务建成，且不依赖额外登记字段", sorted(st["entries"]), ["core-001"])
        check("验证命令仍拒绝自报式描述",
              new_task(p1, "core-206", A, "core", cmd=['已验证 ok'])[0], 2)
        check("可选验证字段的拒绝未写入日志",
              sum("core-20" in l for l in raw_log(p1, "core")), 0)
        check("附加 触碰红线 ⇒ 留给人，机器不得建",
              run(p1, "new", "--by", A, "--group", "core", "--id", "core-208", "--goal", "上线",
                  "--cmd", "x", "--expect", "1", "--redline")[0], 2)
        check("正控（补建）依赖填**既有 ID** ⇒ 允许（有前置＝不得并行）",
              new_task(p1, "core-002", A, "core", dep="core-001")[0], 0)

        # ══ 正控① / 负控① / 负控②：租约 · 回收 · fencing ═══════════════════════════
        rc, _ = run(p1, "claim", "--group", "core", "--id", "core-001", "--by", A)
        check("正控（前置）alice 认领 core-001 ⇒ 落一行 op=claim", (rc, ops(p1, "core")[-1]), (0, "claim"))
        check("附加 有前置未收口 ⇒ **不得并行**（认领被拒 rc=4）",
              run(p1, "claim", "--group", "core", "--id", "core-002", "--by", B)[0], 4)
        rc, o = run(p1, "reclaim", "--group", "core", "--id", "core-001", "--by", B)
        check("正控① hb **未**过期 ⇒ 回收**被拒**（rc=4）", rc, 4)
        check("正控① 被拒的回收**留了痕**（日志尾 = reject）", ops(p1, "core")[-1], "reject")
        hb = p1 / "coop" / "sessions" / A / "CARD.md"
        # ⭐ 租约 TTL = **条目自己的 `--ttl-min-task`**（`new_task` 一律落 `DEF["ttl"]` = 30 分钟），
        #    ⛔ 不是全局默认 20。⇒ 先验这条**能为假**：倒拨 25 分钟（> 全局 20、< 条目 30）
        #    必须判**未过期**。⚠️ 少了这一步，下面「倒拨 35 分钟 ⇒ 回收成功」在「TTL 恒等于全局 20」
        #    的旧实现下**也照样通过** ⇒ 那一条对本次改动**零鉴别力**。
        old = time.time() - (25 * 60)
        os.utime(hb, (old, old))
        rc, o = run(p1, "reclaim", "--group", "core", "--id", "core-001", "--by", B)
        check("负控①（鉴别力）25 分钟 < 条目时限 30 ⇒ **未**过期、回收被拒（rc=4）", rc, 4)
        check("负控①（鉴别力）被拒也留痕（日志尾 = reject）", ops(p1, "core")[-1], "reject")
        old = time.time() - (30 * 60 + 300)          # 条目时限 30 分钟 ⇒ 把名片 mtime 倒拨 35 分钟
        os.utime(hb, (old, old))
        n_before = len(raw_log(p1, "core"))
        rc, o = run(p1, "reclaim", "--group", "core", "--id", "core-001", "--by", B)
        check("负控① hb 过期 ⇒ 回收成功（rc=0）", rc, 0)
        check("负控① 回收**追加了恰好一行**日志", len(raw_log(p1, "core")) - n_before, 1)
        check("负控① 追加那行的 op = reclaim", ops(p1, "core")[-1], "reclaim")
        e = status(p1, "core")["entries"]["core-001"]
        check("负控① gen 由 1 递增到 2", e["gen"], 2)
        check("负控① 回收后条目回到 open（任何会话可再认领）", e["state"], "open")
        rc, o = run(p1, "renew", "--group", "core", "--id", "core-001", "--by", A, "--gen", "1")
        check("负控② 僵尸拿**旧 gen**续约 ⇒ 被拒（rc=3）", rc, 3)
        check("负控② 被拒的写**留了痕**（日志尾 = reject）", ops(p1, "core")[-1], "reject")
        rc, _ = run(p1, "claim", "--group", "core", "--id", "core-001", "--by", B)
        check("负控② 换人重新认领 ⇒ 成功", rc, 0)
        check("负控② 新持有者的 gen = 3（旧令牌结构性失效）",
              status(p1, "core")["entries"]["core-001"]["gen"], 3)
        rc, o = run(p1, "claim", "--group", "core", "--id", "core-001", "--by", A, "--gen", "1")
        check("负控② 僵尸拿旧 gen 再认领 ⇒ 被拒（CAS，rc=3）", rc, 3)
        rc, o = run(p1, "claim", "--group", "core", "--id", "core-001", "--by", A)
        check("负控② hb 未过期 ⇒ 别人不许抢（rc=4）", rc, 4)
        rc, o = run(p1, "claim", "--group", "core", "--id", "core-001", "--by", B)
        check("附加 在途件数封顶：本人已有 1 条在途 ⇒ 再认领被拒（rc=4）", rc, 4)

        # ══ 负控⑥ · 收口门的牙齿 · 终止条件两向 · 正控⑤（N=1 多角色）══════════════════
        check("正控（前置）api-001 创建", new_task(p1, "api-001", A, "api")[0], 0)
        check("正控（前置）api-002 创建", new_task(p1, "api-002", A, "api")[0], 0)
        run(p1, "claim", "--group", "api", "--id", "api-001", "--by", B)
        rc, o = run(p1, "review", "--group", "api", "--id", "api-001", "--by", B)
        check("业务校验：无验证命令 ⇒ 不得转 review（rc=2）", rc, 2)
        rc, _ = run(p1, "review", "--group", "api", "--id", "api-001", "--by", B,
                    "--verify-cmd", 'python3 -c "print(1)"')
        check("正控（前置）纯 builder claim 后带验证命令 ⇒ 转 review", rc, 0)
        (gdir(p1, "api") / "VERDICT-api-001.md").write_text(
            '- **复跑**：`python3 -c "print(1)"` ⇒ 1\n'
            '- **负控**：`python3 -c "print(0)"` ⇒ 0\n', encoding="utf-8")
        rc, o = run(p1, "close", "--group", "api", "--id", "api-001", "--by", B)
        check("负控⑥ 显式 VERDICT 的产出者自审 ⇒ 被拒（rc=7）", rc, 7)
        check("负控⑥ 拒绝理由点名独立复核要求", "独立收口" in o, True)
        (gdir(p1, "api") / "VERDICT-api-001.md").write_text(
            '- **复跑**：`python3 -c "print(1)"` ⇒ 1\n', encoding="utf-8")
        rc, o = run(p1, "close", "--group", "api", "--id", "api-001", "--by", A)
        check("判决缺**负控读数** ⇒ 状态机拒收（rc=7）", rc, 7)
        check("负控 拒收理由点名「负控」", "负控" in o, True)
        rc, o = run(p1, "close", "--group", "api", "--id", "api-001", "--by", "carol-e5f6",
                    "--verdict", "/etc/hostname")
        check("负控 判决件绝对路径不得逃出组目录（rc=7）", rc, 7)
        check("负控 拒绝理由点名「组目录内」", "组目录内" in o, True)
        (gdir(p1, "api") / "VERDICT-api-001.md").write_text(
            '- **复跑**：`python3 -c "print(1)"` ⇒ 1\n'
            # ⭐ 负控行**故意含后续冒号**（真盘形态 = 本仓标准跑法里的 `-p no:randomly`，
            #    以及锚点写法 `pkg::sym`）：旧 `VERDICT_NEG_RE` 的 `[^\n]*` **贪婪**会把捕获
            #    切到**最后一个**冒号之后 ⇒ 落库的是一条无意义尾巴。夹具不含后续冒号时，
            #    贪婪与非贪婪捕到的都是整条 ⇒ **旧自测对这条缺陷结构性全盲**。
            '- **负控**：`python3 -c "print(0)" -p no:randomly` ⇒ 0（拿一个已知会违反的构造确认它会报红）\n',
            encoding="utf-8")
        rc, _ = run(p1, "close", "--group", "api", "--id", "api-001", "--by", "carol-e5f6")
        check("正控 非产出者纯 builder ＋ 判决含负控 ⇒ 收口成功", rc, 0)
        check("负控⑪ 负控行含后续冒号 ⇒ 落库 `negctl` 是**整条命令**，⛔ 不是最后一个冒号之后的尾巴",
              json.loads(raw_log(p1, "api")[-1]).get("negctl"),
              '`python3 -c "print(0)" -p no:randomly` ⇒ 0（拿一个已知会违反的构造确认它会报红）')
        check("附加 组级终止（一）只 1/2 收口 ⇒ 不终止", prog(p1, "--group", "api")[1]["terminated"], False)
        # 正控⑤：alice 一顶帽子都不摘，独自把 api-002 走完 ⇒ 降级为**显式标注**，⛔ 不是卡死
        run(p1, "claim", "--group", "api", "--id", "api-002", "--by", A)
        run(p1, "review", "--group", "api", "--id", "api-002", "--by", A,
            "--verify-cmd", 'python3 -c "print(2)"')
        (gdir(p1, "api") / "VERDICT-api-002.md").write_text(
            '- **复跑**：`python3 -c "print(2)"` ⇒ 2\n- **负控**：`python3 -c "print(-1)"` ⇒ -1\n',
            encoding="utf-8")
        rc, o = run(p1, "close", "--group", "api", "--id", "api-002", "--by", A, "--degraded-close")
        check("正控⑤ N=1（同一会话独走全流程）⇒ **能推进**（rc=0）", rc, 0)
        check("正控⑤ 降级被**显式标注**（日志 op=close 且 degraded=true）",
              json.loads(raw_log(p1, "api")[-1]).get("degraded"), True)
        rc, d, _ = prog(p1)
        check("正控⑤ 进度条把降级收口**单列印出**（⛔ 不静默当正常收口）",
              d["ops"]["degraded_closed"] if d else None, 1)
        check("附加 三层读数 L1 = 2/5 收口（分母含新加的 `gamma` 那条）",
              (d["layer1"]["closed"], d["layer1"]["total"]) if d else None, (2, 5))
        check("附加 三层读数 L2 = 1/3 组终止（core / api / gamma）",
              (d["layer2"]["terminated"], d["layer2"]["total"]) if d else None, (1, 3))
        check("附加 L3 未配置 ⇒ None（⛔ 不印 0/0）", d["layer3"] if d else "x", None)
        check("附加 TTL **不带参取默认** 20 分钟（分钟级）", d["ttl_min"] if d else None, 20.0)
        check("附加 ⭐ 条目时限优先：claim 行里落的 `ttl_min` = 条目自己的 `--ttl-min-task` 30"
              "（⛔ 不是全局 20），且它在**认领那一刻冻结**（CAS）",
              json.loads(next(l for l in raw_log(p1, "core") if json.loads(l).get("op") == "claim"))
              .get("ttl_min"), 30.0)
        vf = gdir(p1, "api") / "VERDICT-api-001.md"
        keep = vf.read_text(encoding="utf-8")
        vf.unlink()
        _api_r = prog(p1, "--group", "api")[1]
        check("移除判决件不撤销工作项收口，但会即时降级验证状态",
              (_api_r["terminated"], _api_r["unverified_ids"]),
              (True, ["api-001", "api-002"]))
        vf.write_text(keep, encoding="utf-8")
        _api_r = prog(p1, "--group", "api")[1]
        check("恢复判决件后仍单列无独立复核的收口",
              (_api_r["terminated"], _api_r["unverified_ids"]),
              (True, ["api-002"]))

        # ══ `close --verdict` 的**基准**：裸名必须按**组目录**解析（`GAP-SICP-0008`）════════
        # 病根：缺省按组目录、显式值按 **CWD** ⇒ **同一裸名**两种基准结果不同 —— 只写文件名
        # 会被误报「缺判决件」（两次**独立**复现：`g1v2-verifier-9b24` / `g7v-verifier-9455`，均 rc=7）。
        # ⭐ 控制件**两向**：① 裸名（件在组目录里）必须**命中** —— ⛔ 从前这条会是 7；
        #                  ② 组外裸名必须**仍被拒**，且理由**点名基准与解析出的路径**（报的原因也得是真原因）。
        run(p1, "group-new", "--name", "vb", "--by", A)
        for i in ("vb-001", "vb-002"):
            check(f"（前置）基准控制夹具 {i}", new_task(p1, i, A, "vb")[0], 0)
            run(p1, "claim", "--group", "vb", "--id", i, "--by", A)
            run(p1, "review", "--group", "vb", "--id", i, "--by", A,
                "--verify-cmd", 'python3 -c "print(3)"')
        (gdir(p1, "vb") / "VERDICT-vb-001.md").write_text(
            '- **复跑**：`python3 -c "print(3)"` ⇒ 3\n- **负控**：`python3 -c "print(-3)"` ⇒ -3\n',
            encoding="utf-8")
        rc, o = run(p1, "close", "--group", "vb", "--id", "vb-001", "--by", B,
                    "--verdict", "VERDICT-vb-001.md")
        check("负控㉚ `--verdict` **裸名**（件在组目录里）⇒ 必须命中（rc=0；"
              "⛔ 修复前按 CWD 解析 ⇒ 误报「缺判决件」rc=7）", rc, 0)
        rc, o = run(p1, "close", "--group", "vb", "--id", "vb-002", "--by", B,
                    "--verdict", "no-such-verdict-zzz.md")
        check("负控㉚ 反向：组目录里**没有**的裸名 ⇒ 仍须拒（rc=7；⛔ 证明上一条不是「一律放行」）",
              rc, 7)
        check("负控㉚ 拒的理由**点名基准**且给出解析出的绝对路径（⛔ 不是光说「缺判决件」）",
              ("组目录" in o, "no-such-verdict-zzz.md" in o, os.sep + "vb" in o),
              (True, True, True))
        check("负控㉚ 反向未改态（vb-002 仍在 review）",
              status(p1, "vb")["entries"]["vb-002"]["state"], "review")

        # ══ 任务状态机：建的边界 · block 的牙齿 · unblock · cancel/void ═══════════════════
        # ⭐ 每条都**必须能失败**（PROTOCOL §12.14：只印不判的门禁 = 装饰）。
        run(p1, "group-new", "--name", "sm", "--by", A)
        for i in ("sm-001", "sm-002", "sm-003"):
            check(f"（前置）状态机夹具 {i}", new_task(p1, i, A, "sm")[0], 0)
        # -- 建的边界：ID 形态 / 依赖存在性 / 依赖自环 --
        check("负控⑬ 依赖**不存在** ⇒ 拒建（rc=2；⛔ 拼错的依赖会让这条永远不可认领）",
              new_task(p1, "sm-901", A, "sm", dep="nope-001")[0], 2)
        check("负控⑬ 依赖**自环**（自己依赖自己）⇒ 拒建（rc=2）",
              new_task(p1, "sm-902", A, "sm", dep="sm-902")[0], 2)
        check("负控⑬ ID 形态非法（带 `/`，会进 `VERDICT-<ID>.md` 文件名）⇒ 拒建（rc=2）",
              new_task(p1, "sm/903", A, "sm")[0], 2)
        # ⭐ 依赖的**组界**：`new` 与 `claim` 必须用同一个判据。⛔ 从前 `new` 自己扫**全仓**、
        #    `claim` 只查**本组** ⇒ 一条跨组前置建的时候被收下、领的时候**永远报「不存在」**
        #    （原因还是假的），而那条从此**认领不了**。
        rc, o = new_task(p1, "sm-905", A, "sm", dep="gamma-001")
        check("负控㉖ 依赖指向**别的组**的既有 ID ⇒ 拒建（rc=2；⭐ `--dep` 只认本组）", rc, 2)
        check("负控㉖ 拒的理由是**跨组并点名那个组**，⛔ 不是「不存在」（报的原因也得是真原因）",
              ("跨组" in o, "不存在" in o, "gamma" in o), (True, False, True))
        check("负控㉖ 被拒项没有进 TODO.md（⛔ 只印一句话不算拒）",
              "sm-905" in (gdir(p1, "sm") / "TODO.md").read_text(encoding="utf-8"), False)
        check("负控⑬ 三次被拒**都没有**进 TODO.md",
              sorted(status(p1, "sm")["entries"]), ["sm-001", "sm-002", "sm-003"])
        check("正控（补建）依赖填**同组既有 ID** ⇒ 允许",
              new_task(p1, "sm-004", A, "sm", dep="sm-002")[0], 0)
        # -- block 的牙齿：被阻塞的条目**挡认领**（⛔ 从前 claim 会静默穿过去）--
        check("（前置）sm-001 被认领", run(p1, "claim", "--group", "sm", "--id", "sm-001",
                                       "--by", A)[0], 0)
        check("（前置）持有者把 sm-001 标阻塞", run(p1, "block", "--group", "sm", "--id", "sm-001",
                                            "--by", A, "--target", "sm-999")[0], 0)
        st_sm = status(p1, "sm")["entries"]
        check("负控⑭ 态 = `blocked-by:sm-999` 且持有者**已清空**",
              (st_sm["sm-001"]["state"], st_sm["sm-001"]["owner"]), ("blocked-by:sm-999", None))
        check("负控⑭ 被阻塞 ⇒ **别人**也认领不了（rc=4；⛔ block 不是装饰）",
              run(p1, "claim", "--group", "sm", "--id", "sm-001", "--by", B)[0], 4)
        check("负控⑭ 被阻塞 ⇒ 挂阻塞的本人**也**认领不了（先解阻塞）",
              run(p1, "claim", "--group", "sm", "--id", "sm-001", "--by", A)[0], 4)
        # ⭐ 退出码**分类**也是判据：`blocked` 是**状态前置**（4），⛔ 不是代际号问题（3）。
        #    —— 报错码若不分类，调用方按 3 去查 `gen`、按 4 去查态，会白跑一半。① 先证它能为假：
        check("负控⑭b 被封的条目 `renew` ⇒ rc=4（状态前置；⛔ 不是 3 的 CAS/代际失败）",
              run(p1, "renew", "--group", "sm", "--id", "sm-001", "--by", A)[0], 4)
        check("负控⑭b 被封的条目 `release` ⇒ rc=4（同上；⛔ 从前这里印 3）",
              run(p1, "release", "--group", "sm", "--id", "sm-001", "--by", A)[0], 4)
        # ② 反向对照：**真的**代际号过旧时仍须是 3 ⇒ 证明上面那个 4 不是「一律返回 4」的恒真子句。
        check("负控⑭b 反向对照：`gen` 过旧仍判 rc=3（⭐ 证明 4 是按态分类、不是恒真）",
              run(p1, "claim", "--group", "sm", "--id", "sm-003", "--by", B, "--gen", "99")[0], 3)
        check("负控⑭b 反向对照未改态", status(p1, "sm")["entries"]["sm-003"]["state"], "open")
        # -- unblock：任何有效会话可解；非阻塞态仍按状态拒绝 --
        check("正控⑦ 纯 builder 会话解阻塞 ⇒ 角色不同不阻断",
              run(p1, "unblock", "--group", "sm", "--id", "sm-001", "--by", "carol-e5f6")[0], 0)
        check("负控⑮ 解的不是阻塞态 ⇒ 拒（rc=4）",
              run(p1, "unblock", "--group", "sm", "--id", "sm-002", "--by", B)[0], 4)
        st_sm = status(p1, "sm")["entries"]
        check("正控⑦ 解阻塞后回到 `open` 且持有者清空（⛔ 不许解成 `in-flight`）",
              (st_sm["sm-001"]["state"], st_sm["sm-001"]["owner"]), ("open", None))
        check("正控⑦ ⛔ 态串里**不再**残留 `blocked-by`",
              "blocked-by" in json.dumps(st_sm, ensure_ascii=False), False)
        check("正控⑦ 解阻塞后**可以**重新认领",
              run(p1, "claim", "--group", "sm", "--id", "sm-001", "--by", A)[0], 0)
        # -- cancel / void：`new` 的逆动作（⛔ 只在无人认领过的 `open` 上）--
        check("正控⑧ 作废建错的 `sm-002` ⇒ 成（rc=0）",
              run(p1, "cancel", "--group", "sm", "--id", "sm-002",
                  "--by", A, "--why", "建重了")[0], 0)
        st_sm = status(p1, "sm")["entries"]
        check("正控⑧ 态 = `closed-<日期>#void`（归 closed 桶）", st_sm["sm-002"]["state"][:7], "closed-")
        check("正控⑧ `void` 标记为真（⭐ 它不是普通收口）", st_sm["sm-002"]["void"], True)
        check("正控⑧ 作废**留痕在日志里**（`op=cancel` ＋ `why` 逐字在）",
              [(json.loads(l).get("op"), json.loads(l).get("why")) for l in raw_log(p1, "sm")
               if json.loads(l).get("id") == "sm-002"
               and json.loads(l).get("op") in ("new", "cancel")], [("new", None), ("cancel", "建重了")])
        check("正控⑧ ⛔ 条目**仍留在 TODO.md**（ID 一旦分配永不复用）",
              "sm-002" in (gdir(p1, "sm") / "TODO.md").read_text(encoding="utf-8"), True)
        check("负控⑯ 有人认领过的（`sm-001` 在途）⇒ 拒作废（rc=4）",
              run(p1, "cancel", "--group", "sm", "--id", "sm-001", "--by", A,
                  "--why", "想撤")[0], 4)
        check("负控⑯ 已 `#void` 的再作废 ⇒ 拒（不是 open）",
              run(p1, "cancel", "--group", "sm", "--id", "sm-002", "--by", A,
                  "--why", "再来一次")[0], 4)
        check("负控⑯ 不给 `--why` ⇒ argparse 拒（rc=2，⛔ 不许不留痕地抹账）",
              run(p1, "cancel", "--group", "sm", "--id", "sm-003", "--by", A)[0], 2)
        check("负控⑯ 被拒三次**都没有**改 `sm-003` 的态",
              status(p1, "sm")["entries"]["sm-003"]["state"], "open")
        # -- void 的收口语义：算收口 ⇒ 不挡终止，但**豁免判决件**且**必须显式印出** --
        run(p1, "group-new", "--name", "vd", "--by", A)
        check("（前置）vd 组落一条并作废它",
              (new_task(p1, "vd-001", A, "vd")[0],
               run(p1, "cancel", "--group", "vd", "--id", "vd-001", "--by", A, "--why", "建错组了")[0]),
              (0, 0))
        rc, dvd, _ = prog(p1, "--group", "vd")
        check("正控⑨ 组里只有一条 `#void` ⇒ **算收口**（无判决件也终止）",
              (dvd["closed"], dvd["terminated"]) if dvd else None, (1, True))
        check("正控⑨ 作废件**必须单列印出**（⛔ 不静默当普通收口）",
              dvd["void_ids"] if dvd else None, ["vd-001"])
        # ⭐ 反向自证：`sm` 组此刻**不终止**（`sm-001`/`sm-003` 未收口），且它的「缺判决件」理由
        #    必须**不点名** `sm-002` —— 若豁免失效，`sm-002` 会出现在缺判决件名单里 ⇒ 这条能为假。
        rc, dsm, _ = prog(p1, "--group", "sm")
        check("正控⑨ 反向自证：`sm` 的缺判决件理由里**不含**那条 `#void`",
              any("VERDICT" in r and "sm-002" in r for r in (dsm or {}).get("reasons", [])), False)
        check("正控⑨ 反向自证：`sm` 里 `#void` 确实被单列（否则上一条是空转）",
              (dsm or {}).get("void_ids"), ["sm-002"])

        # ══ 负控㉒㉓㉔㉕ · 正控⑬⑭：`reopen` 的**定义域** ══════════════════════════════
        # ⛔ 缺陷：`reopen` 从前**没有任何状态前置**（只拒「持有者本人」）⇒ 一把万能键，三种后果：
        #   ① 在途件 ⇒ 租约被**静默抹掉**（不带 `reclaim` 行、`gen` 不递增）⇒ 原持有者回来接着写（§12.9 同病）
        #   ② 被封件 ⇒ `blocked_by` 与 `--why` 被静默抹掉，绕过 `unblock` 的门禁与留痕
        #   ③ `open` 件 ⇒ 无转换可翻，却照印一行「✅ → open」（**假转换**）
        # 夹具：`sm-001` 是 A 的在途件、`sm-003` 是 `open`、`sm-002` 是 `#void`。
        st_sm = status(p1, "sm")["entries"]
        check("（前置）夹具三态就位：sm-003=open · sm-001=in-flight(A) · sm-002=#void",
              (st_sm["sm-003"]["state"], st_sm["sm-001"]["state"], st_sm["sm-001"]["owner"],
               st_sm["sm-002"]["void"]), ("open", "in-flight", A, True))
        rc, o = run(p1, "reopen", "--group", "sm", "--id", "sm-003", "--by", B)
        check("负控㉒ `reopen` 一个**本就 `open`** 的条目 ⇒ 拒（rc=4；⛔ 从前照印「✅ → open」）", rc, 4)
        check("负控㉒ 被拒留痕（日志尾 = reject）", ops(p1, "sm")[-1], "reject")
        rc, o = run(p1, "reopen", "--group", "sm", "--id", "sm-001", "--by", B)
        check("负控㉓ ⭐ **非持有者** `reopen` 一个**在途**件 ⇒ 拒（rc=4）"
              "（⛔ 从前它成功 ⇒ 租约被静默抹掉）", rc, 4)
        st_sm = status(p1, "sm")["entries"]["sm-001"]
        check("负控㉓ ⭐ 那条在途租约**一分没动**（态仍 in-flight、持有者仍 A、`gen` 未变）",
              (st_sm["state"], st_sm["owner"], st_sm["gen"]), ("in-flight", A, 2))
        check("负控㉓ 日志里**一条 `reopen` 都没有**（拒绝留痕 ≠ 转换发生）",
              "reopen" in ops(p1, "sm"), False)
        check("（前置）持有者把在途的 sm-001 标阻塞",
              run(p1, "block", "--group", "sm", "--id", "sm-001", "--by", A,
                  "--target", "sm-999")[0], 0)
        rc, o = run(p1, "reopen", "--group", "sm", "--id", "sm-001", "--by", B)
        check("负控㉔ 被封的条目走 `reopen` ⇒ 拒（rc=4；⛔ 从前它把阻塞**静默抹掉**）", rc, 4)
        check("负控㉔ 阻塞原样保留（`blocked_by` 还在 ⇒ `unblock` 仍有得解）",
              (status(p1, "sm")["entries"]["sm-001"]["state"], "reopen" in ops(p1, "sm")),
              ("blocked-by:sm-999", False))
        check("（收尾）解阻塞 ⇒ 回到 open，A 的在途件清零",
              run(p1, "unblock", "--group", "sm", "--id", "sm-001", "--by", B)[0], 0)
        # -- ⭐ 前置是**作废件**：§6 把作废计为收口 ⇒ 放行；但前提**从未交付** ⇒ 放行那一刻要点名 --
        rc, o = run_json(p1, "claim", "--group", "sm", "--id", "sm-004", "--by", A)
        check("正控⑭ 前置是 `#void` ⇒ **放行**（§6：作废算收口，⛔ 不许把它变成永久卡死）", rc, 0)
        check("正控⑭ ⭐ 但**点名**说出「它的前提从未交付」（⛔ 静默放行 = 把没做印成做完了）",
              (json.loads(o)["dep_void_warn"] is not None, "作废件" in json.loads(o)["dep_void_warn"]
               if json.loads(o)["dep_void_warn"] else False), (True, True))
        check("（收尾）sm-004 交还",
              run(p1, "release", "--group", "sm", "--id", "sm-004", "--by", A)[0], 0)
        check("正控 纯 builder 作废 open 条目 ⇒ 角色不同不阻断",
              run(p1, "cancel", "--group", "sm", "--id", "sm-004", "--by", "carol-e5f6",
                  "--why", "自测后恢复")[0], 0)
        check("正控 作废日志记录纯 builder 操作者",
              json.loads(raw_log(p1, "sm")[-1]).get("by"), "carol-e5f6")
        check("正控 纯 builder 恢复作废条目 ⇒ 回 open",
              run(p1, "reopen", "--group", "sm", "--id", "sm-004", "--by", "carol-e5f6")[0], 0)
        # -- 定义域**之内**必须能翻：`review` 件 --
        check("（前置）sm-003 认领 → 转 review",
              (run(p1, "claim", "--group", "sm", "--id", "sm-003", "--by", A)[0],
               run(p1, "review", "--group", "sm", "--id", "sm-003", "--by", A,
                   "--verify-cmd", 'python3 -c "print(3)"')[0]), (0, 0))
        rc, _ = run(p1, "reopen", "--group", "sm", "--id", "sm-003", "--by", B, "--why", "判据没跑对")
        check("正控⑬ `review` 件退回 ⇒ 成（rc=0），态回 `open`",
              (rc, status(p1, "sm")["entries"]["sm-003"]["state"]), (0, "open"))
        check("正控⑬ 退回落了 `was`（退自哪个态，⛔ 不靠事后猜）",
              json.loads(raw_log(p1, "sm")[-1]).get("was"), "review")
        # -- ⭐ 反向对照：**没有**作废前置时，那条告警须**不出现**（否则它是恒真子句、不是判据）--
        rc, o = run_json(p1, "claim", "--group", "sm", "--id", "sm-003", "--by", A)
        check("正控⑭ 反向对照：前置填 `none` 的条目认领 ⇒ `dep_void_warn` 为 None（⛔ 告警不是恒真）",
              (rc, json.loads(o)["dep_void_warn"]), (0, None))
        run(p1, "review", "--group", "sm", "--id", "sm-003", "--by", A,
            "--verify-cmd", 'python3 -c "print(3)"')
        # -- 终局件（含 `#void`）：§6 唯一的回头路 --
        rc, _ = run(p1, "reopen", "--group", "sm", "--id", "sm-002", "--by", B, "--why", "又需要它了")
        check("正控⑬ 作废件 `#void` 也走 `reopen` 回头（rc=0，且 `void` 标记被清）",
              (rc, status(p1, "sm")["entries"]["sm-002"]["state"],
               status(p1, "sm")["entries"]["sm-002"]["void"]), (0, "open", False))
        # -- 任意角色的有效会话都能翻定义域内的 reopen --
        check("（前置）纯 orchestrator 会话建立",
              run(p1, "session-new", "--name", "dan", "--sid", "dan-o5o5",
                  "--roles", "orchestrator")[0], 0)
        check("正控⑬ 纯 `orchestrator` 会话能翻 `reopen`",
              run(p1, "reopen", "--group", "sm", "--id", "sm-003", "--by", "dan-o5o5")[0], 0)
        run(p1, "claim", "--group", "sm", "--id", "sm-003", "--by", A)
        run(p1, "review", "--group", "sm", "--id", "sm-003", "--by", A,
            "--verify-cmd", 'python3 -c "print(3)"')
        rc = run(p1, "reopen", "--group", "sm", "--id", "sm-003", "--by", "carol-e5f6")[0]
        check("正控㉕ 纯 builder 会话翻 `reopen` ⇒ 成且由它留下操作者记录",
              (rc, status(p1, "sm")["entries"]["sm-003"]["state"],
               json.loads(raw_log(p1, "sm")[-1]).get("by")), (0, "open", "carol-e5f6"))

        # ══ 负控⑫ · 判据行 ≠ 声明行（门禁须锚在**列表项形态**上）══════════════════════
        # 缺陷：`search` 取全文**第一条**匹配 ⇒ 此前只认「含 `负控` ＋冒号」⇒ 声明行
        # `- **负控插件**：…` 与散文提及都顶替判据行；**只有声明行**时 `close` 照样放行。
        check("正控（前置）api-003 创建", new_task(p1, "api-003", A, "api")[0], 0)
        run(p1, "claim", "--group", "api", "--id", "api-003", "--by", A)
        run(p1, "review", "--group", "api", "--id", "api-003", "--by", A,
            "--verify-cmd", 'python3 -c "print(3)"')
        # ① 只有**声明行**、无判据行 ⇒ 门禁必须拒（改前：放行 ⇒ 假绿）
        (gdir(p1, "api") / "VERDICT-api-003.md").write_text(
            '- **复跑**：`python3 -c "print(3)"` ⇒ 3\n'
            '- **负控插件**：⛔ 无独立插件 —— 本件的负控由套件本体承担。\n',
            encoding="utf-8")
        rc, o = run(p1, "close", "--group", "api", "--id", "api-003", "--by", B)
        check("负控⑫ 判决里**只有声明行**、无判据行 ⇒ 状态机拒收（rc=7）", rc, 7)
        check("负控⑫ 拒收理由仍点名「负控」", "负控" in o, True)
        # ② 声明行**在前**、判据行在后 ⇒ 放行，且落库的是**判据行**那一段
        (gdir(p1, "api") / "VERDICT-api-003.md").write_text(
            '- **复跑**：`python3 -c "print(3)"` ⇒ 3\n'
            '- **负控插件**：⛔ 无独立插件 —— 本件的负控由套件本体承担。\n'
            '- **负控**：`python3 -c "print(0)" -p no:randomly` ⇒ 0（拿一个已知会违反的构造确认它会报红）\n',
            encoding="utf-8")
        rc, _ = run(p1, "close", "--group", "api", "--id", "api-003", "--by", B)
        check("正控（前置）声明行在前、判据行在后 ⇒ 收口成功", rc, 0)
        check("负控⑫ 落库 `negctl` 取**判据行**（⛔ 不是更早那条声明行，也⛔ 不是最后一个冒号之后的尾巴）",
              json.loads(raw_log(p1, "api")[-1]).get("negctl"),
              '`python3 -c "print(0)" -p no:randomly` ⇒ 0（拿一个已知会违反的构造确认它会报红）')

        # ══ 附加：态只认日志（手写 `closed` **不算数**）═══════════════════════════════
        run(p2, "session-new", "--name", "alice", "--sid", A)
        new_task(p2, "core-001", A, "core")
        with open(gdir(p2, "core") / "TODO.md", "a", encoding="utf-8") as f:
            f.write("- **状态**：`closed-2026-01-01`（手写，v2 起不算数）\n")
        _, d, _ = prog(p2)
        check("附加 反向自证：`TODO.md` 里手写 `closed` ⇒ **不算收口**",
              d["groups"]["core"]["buckets"]["closed"] if d else None, 0)
        check("附加 反向自证：该条仍落在 open 桶",
              d["groups"]["core"]["buckets"]["open"] if d else None, 1)
        check("附加 遗留态行被**计数上报**（⛔ 不静默）",
              d["ops"]["legacy_state_lines"] if d else None, 1)

        # ══ 会话注销 · 邮箱归档（`overdue` → `attic`）· 销毁边界 ═══════════════════════
        run(p2, "session-new", "--name", "bob", "--sid", B)
        check("（前置）p2 里 alice 认领 core-001（拿到在途租约）",
              run(p2, "claim", "--group", "core", "--id", "core-001", "--by", A)[0], 0)
        check("负控⑰ 持有在途租约时注销自己 ⇒ 拒（rc=4；⛔ 注销不许甩掉租约）",
              run(p2, "session-end", "--by", A)[0], 4)
        check("负控⑰ 被拒后**没有**留下注销记录（日志逐行数）",
              sum(1 for l in (p2 / "coop/SESSION.log").read_text(encoding="utf-8").splitlines()
                  if json.loads(l).get("op") == "session-end"), 0)
        check("负控⑰ 跨会话注销（`--session` ≠ `--by`）⇒ 拒（rc=6，越权）",
              run(p2, "session-end", "--by", A, "--session", B)[0], 6)
        check("（前置）交还租约", run(p2, "release", "--group", "core", "--id", "core-001",
                                "--by", A)[0], 0)
        check("正控⑩ 无在途租约 ⇒ 注销成功（rc=0）",
              run(p2, "session-end", "--by", A, "--why", "本班次收工")[0], 0)
        check("负控⑱ 已注销的会话再心跳 ⇒ 拒（rc=6）", run(p2, "beacon", "--by", A)[0], 6)
        check("负控⑱ 已注销的会话再认领 ⇒ 拒（rc=6；⛔ 写动作一律拒收）",
              run(p2, "claim", "--group", "core", "--id", "core-001", "--by", A)[0], 6)
        # ⭐ `gate()` 的射程＝**全部写入口**：续约/释放/阻塞/回收 从前各漏一处 ⇒
        #    已注销会话能 `reclaim --take` 拿到新租约再 `renew` 无限续持（复现过的旁路）。
        check("负控⑱ 已注销的会话再续约/释放/阻塞/回收 ⇒ 一律拒（rc=6）",
              [run(p2, "renew", "--group", "core", "--id", "core-001", "--by", A)[0],
               run(p2, "release", "--group", "core", "--id", "core-001", "--by", A)[0],
               run(p2, "block", "--group", "core", "--id", "core-001", "--by", A,
                   "--target", "late-bypass")[0],
               run(p2, "reclaim", "--group", "core", "--id", "core-001", "--by", A,
                   "--take")[0]], [6, 6, 6, 6])
        check("（前置）bob 认领 `core-001` 并把名片放到过期",
              run(p2, "claim", "--group", "core", "--id", "core-001", "--by", B)[0], 0)
        bob_card = p2 / "coop" / "sessions" / B / "CARD.md"
        aged_b = time.time() - 3600
        os.utime(bob_card, (aged_b, aged_b))
        check("负控⑱ 已注销会话对**过期**租约 `reclaim --take` ⇒ 仍拒（rc=6；⛔ 不复活成持有者）",
              run(p2, "reclaim", "--group", "core", "--id", "core-001", "--by", A,
                  "--take")[0], 6)
        check("负控⑱ 被拒后**没有**留下 reclaim 记录（日志逐行数）",
              sum(1 for l in (p2 / "coop/core/LEASE.log").read_text(encoding="utf-8").splitlines()
                  if json.loads(l).get("op") == "reclaim"), 0)
        check("负控⑱ 租约仍归 bob（⛔ 被拒的回收不得动别人的租约）",
              (status(p2, "core")["entries"]["core-001"]["state"],
               status(p2, "core")["entries"]["core-001"]["owner"]), ("in-flight", B))
        run(p2, "release", "--group", "core", "--id", "core-001", "--by", B)
        os.utime(bob_card, (time.time(), time.time()))

        # ⭐ gc 的 `reclaim` 计划 ⇢ 执行之间被合法认领：执行前必须重检现态，
        #    ⛔ 不得用计划期的 gen 覆盖别人的在途租约（那正是「租约被静默抹掉」）。
        run(p2, "session-new", "--name", "dora", "--sid", "dora-d4d4")
        new_task(p2, "gc-race", B, "core")
        check("（前置）bob 认领 `gc-race`", run(p2, "claim", "--group", "core", "--id", "gc-race",
                                            "--by", B)[0], 0)
        os.utime(bob_card, (aged_b, aged_b))
        gc_race_ctx = Coop.Ctx(argparse.Namespace(root=str(p2), ttl_min=None, json=False))
        gc_race_args = argparse.Namespace(
            checkpoint_ttl_days=Coop.C.DEFAULT_CHECKPOINT_TTL_DAYS,
            tmp_ttl_min=Coop.C.DEFAULT_TMP_TTL_MIN,
            overdue_ttl_min=Coop.C.DEFAULT_OVERDUE_TTL_MIN,
            read_ttl_days=Coop.C.DEFAULT_READ_TTL_DAYS)
        reclaim_plan = [item for item in Coop.gc_plan(gc_race_ctx, gc_race_args)
                        if item[0] == "reclaim" and item[1] == "gc-race"]
        check("（前置）`gc-race` 的过期租约进了 reclaim 计划", len(reclaim_plan), 1)
        check("（前置）计划后 bob 交还、dora 合法认领（gen +1）",
              (run(p2, "release", "--group", "core", "--id", "gc-race", "--by", B)[0],
               run(p2, "claim", "--group", "core", "--id", "gc-race", "--by", "dora-d4d4")[0],
               status(p2, "core")["entries"]["gc-race"]["gen"]), (0, 0, 2))
        check("负控GC `gc_apply` 重检现态 ⇒ 跳过该回收（⛔ 不静默抹掉新持有者）",
              (Coop.gc_apply(gc_race_ctx, reclaim_plan),
               status(p2, "core")["entries"]["gc-race"]["state"],
               status(p2, "core")["entries"]["gc-race"]["owner"]), (1, "in-flight", "dora-d4d4"))
        check("（收尾）dora 交还 `gc-race` 租约",
              run(p2, "release", "--group", "core", "--id", "gc-race", "--by", "dora-d4d4")[0], 0)
        os.utime(bob_card, (time.time(), time.time()))
        _, d2, _ = prog(p2)
        check("正控⑩ 进度条把已注销**单列印出**（⛔ 不与「活/死」塌并成一维）",
              d2["ops"]["sessions_ended"] if d2 else None, 1)
        check("正控⑩ 已注销的会话仍在会话池清单里（⛔ 注销 ≠ 抹掉历史）",
              [s["session"] for s in d2["sessions"] if s.get("ended")] if d2 else None, [A])
        # -- 邮箱归档：已注销的会话，`overdue/` 信件搬进 `attic/`，文件夹同轮销毁 --
        #    ⛔ 分两轮是**结构性**的：`inbox` 非空的那一轮只做 `to-overdue`（未读信绝不随文件夹消失）。
        gx = "gina-w7w7"
        run(p2, "session-new", "--name", "gina", "--sid", gx)
        run(p2, "send", "--from", B, "--to", gx, "--type", "question", "--body", "归档夹具")
        box_g = p2 / "coop" / "sessions" / gx
        aged_g = time.time() - 3600          # 超过全局默认 TTL 20 分钟 ⇒ 判死
        os.utime(box_g / "CARD.md", (aged_g, aged_g))
        run(p2, "gc", "--exec", "--overdue-ttl-min", "0", "--stale-min", "999999")
        over_g = sorted(f.name for f in (box_g / "overdue").glob("*.md"))
        check("（前置）第一轮 gc 把过期的未读信挪进 `overdue/`（⛔ 未读信不随文件夹消失）",
              (len(over_g), sorted(f.name for f in (box_g / "inbox").glob("*.md"))), (1, []))
        run(p2, "gc", "--exec", "--overdue-ttl-min", "0", "--stale-min", "999999")
        check("正控⑪ `overdue/` 的信被**逐件**搬进 `sessions/attic/<会话id>/`（⭐ 只增不删）",
              sorted(f.name for f in (p2 / "coop/sessions/attic" / gx).glob("*.md")), over_g)
        check("正控⑪ 归档与销毁在**同一轮**里成对发生 ⇒ 会话文件夹已销毁", box_g.exists(), False)
        # ⚠️ 会话池日志**两个键都用**：`session-new`/`session-end` 落 `by`，
        #    `to-attic`/`drop-session` 落 `session` ⇒ 只按一个键筛会**静默漏掉一半**。
        ops_g = [json.loads(l).get("op") for l in
                 (p2 / "coop/SESSION.log").read_text(encoding="utf-8").splitlines()
                 if (json.loads(l).get("session") or json.loads(l).get("by")) == gx]
        check("正控⑪ 销毁留痕在 `SESSION.log`（`to-attic` 紧邻 `drop-session`；⛔ 不在被删目录里）",
              ops_g, ["session-new", "to-attic", "drop-session"])
        # -- ⭐ 反向自证：**还活着**的会话，`overdue/` 的信 ⛔ 不许被搬走（回看窗口是给活人的）--
        hx = "hank-v6v6"
        run(p2, "session-new", "--name", "hank", "--sid", hx)
        run(p2, "send", "--from", B, "--to", hx, "--type", "question", "--body", "活口夹具")
        run(p2, "gc", "--exec", "--overdue-ttl-min", "0", "--stale-min", "999999")
        box_h = p2 / "coop" / "sessions" / hx
        before_h = sorted(f.name for f in (box_h / "overdue").glob("*.md"))
        check("（前置）活会话的过期未读信已进 `overdue/`（与上一箱走同一路径）", len(before_h), 1)
        run(p2, "gc", "--exec", "--overdue-ttl-min", "0", "--stale-min", "999999")
        check("负控⑲ ⭐ **活着的**会话：`overdue/` 的信原样不动（⛔ 不归档、⛔ 不销毁）",
              (sorted(f.name for f in (box_h / "overdue").glob("*.md")), box_h.exists()),
              (before_h, True))
        check("负控⑲ 活会话的箱 **没有**在 `attic/` 里留下任何东西",
              (p2 / "coop/sessions/attic" / hx).exists(), False)

        # ══ session-new 只登记自身，不顺手清理其他会话 ═══════════════════════════════════════
        #    三类旧会话均须保持原样：① 已读信 ② 未读信 ③ 持在途租约。
        ux, vx = "uma-h1h1", "vic-g2g2"
        run(p2, "session-new", "--name", "uma", "--sid", ux)
        run(p2, "send", "--from", B, "--to", ux, "--type", "question", "--body", "该被归档的信")
        # 消费 ⇒ 落 `read/`（归档的正是这一格）。⚠️ `--box` 是必填：漏了它 ⇒ **静默**停在 `inbox/`，
        #    于是这条正控变成在检另一件事（未读信挡住销毁）⇒ 下面那条前置断言就是为了不让它静默降级。
        run(p2, "drain", "--box", ux, "--by", ux)
        check("（前置）uma 的信已消费进 `read/`、`inbox/` 已空（⛔ 否则本条正控检的是别的事）",
              (len(list((p2 / "coop/sessions" / ux / "read").glob("*.md"))),
               len(list((p2 / "coop/sessions" / ux / "inbox").glob("*.md")))), (1, 0))
        run(p2, "session-new", "--name", "vic", "--sid", vx)
        run(p2, "send", "--from", B, "--to", vx, "--type", "question", "--body", "未读：⛔ 不许被吞")
        stale_t = time.time() - (20 * 60 + 300)      # 与负控① 同一手法：名片 mtime 倒拨 25 分钟
        for sid in (ux, vx):
            os.utime(p2 / "coop/sessions" / sid / "CARD.md", (stale_t, stale_t))
        check("（前置）两箱名片都已做旧 ⇒ 判活为「不活」",
              [time.time() - (p2 / "coop/sessions" / s / "CARD.md").stat().st_mtime > 20 * 60
               for s in (ux, vx)], [True, True])
        rc, o = run(p2, "session-new", "--name", "zoe", "--sid", "zoe-k3k3")
        check("`session-new` 仅登记新会话（rc）", rc, 0)
        check("旧会话的已读邮箱仍在原目录", (p2 / "coop/sessions" / ux).is_dir(), True)
        check("旧会话及其已读信未被归档或删除",
              len(list((p2 / "coop/sessions" / ux / "read").glob("*.md"))), 1)
        check("创建新会话时未触发 sweep 清理输出", "🧹" in o, False)
        check("新会话的文件夹已登记", (p2 / "coop/sessions/zoe-k3k3/CARD.md").is_file(), True)
        check("负控⑳ ⭐ 无主但**有未读信** ⇒ 文件夹仍在（⛔ 未读信不随文件夹消失）",
              (p2 / "coop/sessions" / vx).is_dir(), True)
        check("负控⑳ 那封未读信逐件在场（⛔ 不是只看目录在不在）",
              len(list((p2 / "coop/sessions" / vx / "inbox").glob("*.md"))), 1)
        check("（前置）B 认领 `core-001`（拿到在途租约）",
              run(p2, "claim", "--group", "core", "--id", "core-001", "--by", B)[0], 0)
        os.utime(p2 / "coop/sessions" / B / "CARD.md", (stale_t, stale_t))
        run(p2, "session-new", "--name", "yan", "--sid", "yan-m4m4")
        check("负控㉑ ⭐ 无主但**持在途租约** ⇒ 文件夹仍在（⛔ 先 `reclaim` 留痕才谈销毁）",
              (p2 / "coop/sessions" / B).is_dir(), True)
        check("负控㉑ 那条租约也没被动过（态仍 `in-flight`）",
              status(p2, "core")["entries"]["core-001"]["state"], "in-flight")
        check("（收尾）B 交还租约",
              run(p2, "release", "--group", "core", "--id", "core-001", "--by", B)[0], 0)


        # ══ 正控②/③ · 负控③④ · 正控④：邮箱（一消息一文件）══════════════════════════
        rcv = "carol-x1y2"
        run(p3, "session-new", "--name", "carol", "--sid", rcv)
        inbox = p3 / "coop/sessions" / rcv / "inbox"
        senders = [f"s{i:02d}-{i:04x}" for i in range(N_SENDERS)]
        procs = []
        for s in senders:
            run(p3, "session-new", "--name", s.split("-")[0], "--sid", s)
            procs.append(subprocess.Popen(
                [sys.executable, str(COOP), "--root", str(p3), "send", "--from", s, "--to", rcv,
                 "--type", "question", "--body", f"读数：{s} 投递一条"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
        rcs = [pr.wait() for pr in procs]
        check(f"正控②/{N_SENDERS} 个并发写者全部投递成功（rc）", set(rcs), {0})
        names = sorted(f.name for f in inbox.glob("*.md"))
        check(f"正控② 一消息一文件 ⇒ 消息数 = {N_SENDERS}（不丢不并）", len(names), N_SENDERS)
        froms = sorted(f.read_text(encoding="utf-8").split("from: ")[1].split("\n")[0]
                       for f in inbox.glob("*.md"))
        check("正控③ 8 条消息的**发件人互不相同**（无覆盖、无合并）", froms, sorted(senders))
        check("正控② 文件名 = `定宽 UTC 压缩-发件人-序号.md`（目录序 = 到达序）",
              all(n[8] == "T" and n[15] == "Z" and n.endswith(".md") for n in names), True)
        check("正控② 收件人**未读**计数 = 投递数（进度条同一处读数）",
              prog(p3)[1]["ops"]["mail_unread"], N_SENDERS)
        check("负控④ `type` 写闭集外 ⇒ 报错（rc=2）",
              run(p3, "send", "--from", A, "--to", rcv, "--type", "chit-chat", "--body", "x")[0], 2)
        check("负控④ `handoff` 缺指针 `--point` ⇒ 报错（rc=2）",
              run(p3, "send", "--from", A, "--to", rcv, "--type", "handoff", "--body", "x")[0], 2)
        check("负控④ 盘上**不留半条消息**（inbox 计数不变）", len(list(inbox.glob("*.md"))), N_SENDERS)
        check("负控④ `sessions/tmp/` 不留孤儿",
              len(list((p3 / "coop/sessions/tmp").glob("*"))), 0)
        check("负控③ 往**别人** `read/` 写（drain 别人的箱）⇒ 被拒（rc=6）",
              run(p3, "drain", "--box", rcv, "--by", A)[0], 6)
        check("负控③ 被拒后**无任何文件被移动**（inbox 计数不变）",
              len(list(inbox.glob("*.md"))), N_SENDERS)
        check("正控（前置）本人 drain 自己的箱 ⇒ 成功",
              run(p3, "drain", "--box", rcv, "--by", rcv)[0], 0)
        check("正控（前置）消费后 inbox 清空、read = N",
              (len(list(inbox.glob("*.md"))),
               len(list((p3 / "coop/sessions" / rcv / "read").glob("*.md")))),
              (0, N_SENDERS))
        stem = next(f.name for f in (p3 / "coop/sessions" / rcv / "read").glob("*.md")
                    if f"-{senders[0]}-" in f.name)[:-3]
        rc, o = run(p3, "ack", "--box", rcv, "--by", rcv, "--stem", stem,
                    "--note", "收到：判据已复跑 ⇒ 1")
        check("附加 回执 ack ⇒ 成功（标 `.acked` ＋ 回一条 answer）", rc, 0)
        check("附加 ack 后 read/ 出现 `.acked.md`（改名不动内容）",
              (p3 / "coop/sessions" / rcv / "read" / f"{stem}.acked.md").is_file(), True)
        check("附加 发件人 outbox.log 有 1 行（⛔ 收件方 GC 毁不掉发件历史）",
              len((p3 / "coop/sessions" / senders[0] / "outbox.log").read_text(
                  encoding="utf-8").splitlines()), 1)
        # 正控④：未超 TTL 的未读信 ⇒ 回收器不得动它；同时验 GC **确实在跑**（活性正控）
        rc, o = run(p3, "send", "--from", A, "--to", rcv, "--type", "question", "--body", "未读 · 未超期")
        check("正控（前置）再投一条未读信", rc, 0)
        tmpd = p3 / "coop/sessions/tmp"
        orphan = tmpd / "msg-orphan-leftover.md"
        orphan.write_text("（模拟：投递崩在中转段的孤儿）\n", encoding="utf-8")
        os.utime(orphan, (time.time() - 7200, time.time() - 7200))
        n_unread = len(list(inbox.glob("*.md")))
        rc, o = run(p3, "gc", "--exec", "--stale-min", "999999")
        check("正控④ `gc --exec` 跑完（rc=0）", rc, 0)
        check("附加 GC 活性正控：超过 TTL 的 `sessions/tmp/` 孤儿**真被清掉**",
              len(list(tmpd.glob("*"))), 0)
        check("正控④ 未超 TTL 的未读信 ⇒ **原样留在 inbox**（⛔ 未被移走）",
              len(list(inbox.glob("*.md"))), n_unread)
        check("正控④ `overdue/` 里没有东西（⛔ 不许假回收）",
              len(list((p3 / "coop/sessions" / rcv / "overdue").glob("*"))), 0)
        check("附加 GC 判据里**没有**「按文件大小 / 哪行最长」这一类（dry-run 印判据）",
              "fs mtime" in run(p3, "gc")[1], True)

        # ══ 附加：会话文件夹销毁（⚠️ 一个会话 = 一个文件夹之后最容易做坏的一条）══════════════
        #   两向各一条 —— 单看任一向都证不了：只验「有信的不被删」，回收器整个空转也同形。
        box_e, box_m = "erin-z9z9", "frank-y8y8"
        run(p3, "session-new", "--name", "erin", "--sid", box_e)
        run(p3, "session-new", "--name", "frank", "--sid", box_m)
        rc, _ = run(p3, "send", "--from", A, "--to", box_m, "--type", "question",
                    "--body", "未读：⛔ 不许随文件夹一起消失")
        check("附加（前置）有信的那箱投进 1 条未读", rc, 0)
        aged = time.time() - (20 * 60 + 300)         # 与负控① 同一手法：名片 mtime 倒拨 25 分钟
        for sid in (box_e, box_m):
            os.utime(p3 / "coop/sessions" / sid / "CARD.md", (aged, aged))
        check("附加（前置）两箱名片都已做旧到超过默认 TTL ⇒ 判活必为「不活」",
              [time.time() - (p3 / "coop/sessions" / s / "CARD.md").stat().st_mtime > 20 * 60
               for s in (box_e, box_m)], [True, True])
        rc, o = run(p3, "gc", "--exec", "--stale-min", "999999")
        check("附加 空箱会话（名片过期）⇒ 文件夹**被销毁**", (p3 / "coop/sessions" / box_e).exists(), False)
        check("附加 ⭐ 有未读信的会话 ⇒ 文件夹**仍在**（⛔ 销毁不得吞信）",
              (p3 / "coop/sessions" / box_m).is_dir(), True)
        check("附加 ⭐ 那封未读信逐件在场（⛔ 不是只看目录在不在）",
              len(list((p3 / "coop/sessions" / box_m / "inbox").glob("*.md"))), 1)
        hist = [json.loads(l) for l in (p3 / "coop" / "SESSION.log").read_text(
            encoding="utf-8").splitlines() if l.strip()]
        check("附加 销毁留痕在会话池历史里、且**不在被删的目录里**（两者解耦）",
              any(h.get("op") == "drop-session" and h.get("session") == box_e for h in hist), True)

        # GC dry-plan 与 send/apply 可交错；投递/销毁共锁且销毁时重检新信。
        gc_ctx = Coop.Ctx(argparse.Namespace(root=str(p3), ttl_min=None, json=False))
        gc_args = argparse.Namespace(tmp_ttl_min=Coop.C.DEFAULT_TMP_TTL_MIN,
                                     overdue_ttl_min=Coop.C.DEFAULT_OVERDUE_TTL_MIN,
                                     read_ttl_days=Coop.C.DEFAULT_READ_TTL_DAYS)
        late_box = "gc-late-z9z9"
        run(p3, "session-new", "--name", "gc-late", "--sid", late_box)
        old = time.time() - (20 * 60 + 60)
        os.utime(p3 / "coop/sessions" / late_box / "CARD.md", (old, old))
        late_plan = [p for p in Coop.gc_plan(gc_ctx, gc_args)
                     if p[0] == "drop-session" and p[1] == late_box]
        check("负控 GC 先计划删除空箱会话", len(late_plan), 1)
        late_send_rc, _ = run(p3, "send", "--from", A, "--to", late_box,
                              "--type", "question", "--body", "计划后到达")
        check("正控 旧 GC 计划期间投递仍成功", late_send_rc, 0)
        late_skipped = Coop.gc_apply(gc_ctx, late_plan)
        check("负控 GC 应用旧计划时因新信跳过销毁", late_skipped, 1)
        check("正控 新信与收件会话均保留",
              (len(list((p3 / "coop/sessions" / late_box / "inbox").glob("*.md"))),
               (p3 / "coop/sessions" / late_box).is_dir()), (1, True))

        gone_box = "gc-gone-z8z8"
        run(p3, "session-new", "--name", "gc-gone", "--sid", gone_box)
        os.utime(p3 / "coop/sessions" / gone_box / "CARD.md", (old, old))
        gone_plan = [p for p in Coop.gc_plan(gc_ctx, gc_args)
                     if p[0] == "drop-session" and p[1] == gone_box]
        check("正控 GC 计划仍包含真正过期的空箱", len(gone_plan), 1)
        Coop.gc_apply(gc_ctx, gone_plan)
        gone_send_rc, _ = run(p3, "send", "--from", A, "--to", gone_box,
                              "--type", "question", "--body", "不可投递到已销毁会话")
        check("负控 GC 先销毁后 send 明确拒绝且不复活目录",
              (gone_send_rc, (p3 / "coop/sessions" / gone_box).exists()), (2, False))

        # 保留位（`sessions/tmp` / `attic`）不是会话：⛔ 拒投 —— 往 `tmp/` 投信等于把信投进
        # **投递中转站**，而 GC 会按 mtime 清它 ⇒ 信静默消失（旧实现`mkdir`后照投）。
        tmp_before = sorted(x.name for x in (p3 / "coop/sessions/tmp").glob("*"))
        reserved_rc, _ = run(p3, "send", "--from", A, "--to", "tmp", "--type", "question",
                             "--body", "保留位不是会话")
        check("负控 往保留位 `tmp` 投信 ⇒ 拒（rc=2）", reserved_rc, 2)
        check("负控 拒投后中转站逐件未变（⛔ 不留半条消息）",
              sorted(x.name for x in (p3 / "coop/sessions/tmp").glob("*")), tmp_before)

        # ══ 附加：根指令文件 32 KiB 预算（⛔ 超了不许静默）══════════════════════════════
        rd = p1 / "AGENTS.md"
        keep = rd.read_text(encoding="utf-8")
        check("附加 根指令文件在预算内 ⇒ doctor 不报", "根指令超预算" in run(p1, "doctor")[1], False)
        rd.write_text(keep + ("填充行 0123456789\n" * 4000), encoding="utf-8")
        rc, o = run(p1, "doctor")
        check("附加 根指令文件超 32 KiB ⇒ doctor **报出来**（⛔ 不静默截断）",
              ("根指令超预算" in o, "静默截断" in o), (True, True))
        rd.write_text(keep, encoding="utf-8")
        check("附加 放回原样后 doctor 恢复不报", "根指令超预算" in run(p1, "doctor")[1], False)

        # ══ 附加：无过程件目录 ⇒ rc=2（⛔ 不得静默印 0/0）═════════════════════════════
        p_empty = base / "no-coop"
        p_empty.mkdir()
        check("附加 无 coop 目录 ⇒ 进度条 rc", prog(p_empty)[0], 2)
        check("附加 无 coop 目录 ⇒ 动作 rc", run(p_empty, "status")[0], 2)

        # ══ 正控⑮㉓ · 负控㉕㉖：⭐ 组归档（主目录不堆 —— 新文件夹 ＋ 一行一条索引，§9.6）══════════
        #    判据**不自造**：只搬 `progress.py` 已印「✅ 组级终止：是」的组（同一个 `group_report`）。
        #    两条腿各能单独为假：① 已终局的组**该整体搬走** ② 在跑的组**一件不动**。
        #    ⭐ 承重判据 = 搬前搬后**总读数逐位不变**（只搬目录不移账 ⇒ 分母不漂 = 没造假绿）。
        p5 = base / "p5"
        boot(p5, "done,busy,done2")
        for sid, nm in ((A, "alice"), (B, "bob")):
            run(p5, "session-new", "--name", nm, "--sid", sid)
        new_task(p5, "done-001", A, "done")
        new_task(p5, "busy-001", A, "busy")
        run(p5, "claim", "--group", "done", "--id", "done-001", "--by", A)
        (gdir(p5, "done") / "VERDICT-done-001.md").write_text(
            '- **复跑**：`python3 -c "print(1)"` ⇒ 1\n'
            '- **负控**：`python3 -c "print(0)"` ⇒ 0（拿一个已知会违反的构造确认它会报红）\n',
            encoding="utf-8")
        run(p5, "review", "--group", "done", "--id", "done-001", "--by", A,
            "--verify-cmd", 'python3 -c "print(1)"')
        rc, _ = run(p5, "close", "--group", "done", "--id", "done-001", "--by", B)
        check("（前置）`done` 整组已终局、`busy` 有在跑条目（⛔ 否则下面各条检的是别的事）",
              (rc, prog(p5)[1]["groups"]["done"]["terminated"],
               prog(p5)[1]["groups"]["busy"]["terminated"]), (0, True, False))
        before = prog(p5)[1]
        # -- ① dry-run：⛔ 一件不动（判据只有「组级终止」，⛔ 不按目录大小 / 多久没动清）--
        rc, o = run(p5, "archive")
        check("正控⑮ dry-run 跑得通（rc）", rc, 0)
        check("正控⑮ ⭐ dry-run 点名要搬的**是**已终局的 `done`", "[archive] done" in o, True)
        check("正控⑮ ⭐ 在跑的 `busy` **不在计划里**（⛔ 作业面一件不动）", "[archive] busy" in o, False)
        check("正控⑮ ⛔ dry-run 不动盘：组仍在主目录、归档区未建",
              (gdir(p5, "done").is_dir(), (p5 / "coop/archive").exists()), (True, False))
        # -- ② `--exec`：整组搬走（搬 = 移动，⛔ 不是删）--
        rc, o = run(p5, "archive", "--exec")
        check("正控⑮ `archive --exec` 跑得通（rc）", rc, 0)
        check("正控⑮ ⭐ 已终局的组**整体**搬进 `archive/<组名>/`（清单文件跟着走，⛔ 不是删）",
              ((p5 / "coop/done").exists(), (p5 / "coop/archive/done/TODO.md").is_file()),
              (False, True))
        check("正控⑮ ⭐ 日志与判决件**一件未删**（搬家 ≠ 销毁）",
              ((p5 / "coop/archive/done/LEASE.log").is_file(),
               (p5 / "coop/archive/done/VERDICT-done-001.md").is_file()), (True, True))
        idx = (p5 / "coop/archive/INDEX.md")
        check("正控⑮ 索引落成 `archive/INDEX.md`（⭐ 新文件夹里一行一条已解决任务）", idx.is_file(), True)
        itxt = idx.read_text(encoding="utf-8") if idx.is_file() else ""
        check("正控⑮ ⭐ 索引三件可核：组名 / 条目 ID / 判决件路径",
              [x in itxt for x in ("done", "done-001", "archive/done/VERDICT-done-001.md")],
              [True, True, True])
        check("正控⑮ ⭐ 索引里**没有**在跑的组（⛔ 索引不是主目录的副本）", "busy" in itxt, False)
        # -- ③ 承重：搬前搬后**总读数逐位不变**（⭐ 只搬目录不移账）--
        after = prog(p5)[1]
        check("正控⑮ ⭐⭐ 归档搬前搬后 **L1 逐位不变**（分母没漂）", after["layer1"], before["layer1"])
        check("正控⑮ ⭐⭐ 归档搬前搬后 **L2 逐位不变**（归档组仍在分母里）", after["layer2"], before["layer2"])
        check("正控⑮ ⭐ 归档组**仍按名解析得到**（⛔ 不许报成「无此组」—— 那是假原因）",
              (run(p5, "status", "--group", "done")[0],
               status(p5, "done")["entries"]["done-001"]["state"][:6]), (0, "closed"))
        pr = subprocess.run([sys.executable, str(PROGRESS), "--root", str(p5)],
                            capture_output=True, text=True).stdout
        check("正控⑮ 进度条把它标成**已归档**（⛔ 不许读成「这组没了」）", "📦 已归档" in pr, True)
        rc, do = run_json(p5, "doctor")
        probs = json.loads(do)["problems"] if rc == 0 else []
        check("正控⑮ `archive/INDEX.md` **有消费者** ⇒ doctor 不报「无消费者」",
              any(x["kind"] == "无消费者" and "INDEX.md" in x["path"] for x in probs), False)
        # -- ④ 幂等：再跑一遍不重复搬、索引不追加 --
        sig_idx = hashlib.sha256(idx.read_bytes()).hexdigest()
        rc, o = run(p5, "archive", "--exec")
        check("正控⑮ 再跑一遍 ⇒ rc=0 且**无已终局的组**（幂等，⛔ 不重复搬）",
              (rc, "已终局的组 0 个" in o or "无已终局的组" in o), (0, True))
        check("正控⑮ ⭐ 索引**重算**而非追加（逐位不变 ⇒ 派生件，⛔ 不是流水账）",
              hashlib.sha256(idx.read_bytes()).hexdigest(), sig_idx)
        # -- ⑤ 负控：终局坟墓**不许复活作业面** --
        arc_before = tree_sig(p5 / "coop" / "archive")
        check("负控㉗ ⭐ 往归档组加条目（`new`）⇒ 拒（rc=4；⛔ 不许在坟墓里复活作业面）",
              new_task(p5, "done-002", A, "done")[0], 4)
        check("负控㉗ ⭐ 拒后归档区**逐位未变**（⛔ 半条都不许落）",
              tree_sig(p5 / "coop" / "archive"), arc_before)
        check("负控㉗ 同类写动作（`claim` / `renew`）也一律拒（rc=4）",
              [run(p5, c, "--group", "done", "--id", "done-001", "--by", A)[0]
               for c in ("claim", "renew")], [4, 4])
        check("负控㉘ `group-new` 用**已归档**的组名 ⇒ 拒（rc=2；⛔ 同名两目录会让按组名收表静默互相覆盖）",
              run(p5, "group-new", "--name", "done", "--by", A)[0], 2)
        check("负控㉘ 顶层保留名 `archive` ⇒ 拒（rc=2；⛔ 组与归档区撞名）",
              run(p5, "group-new", "--name", "archive", "--by", A)[0], 2)
        # -- ⑥ 正控⑯：建组这一刻**报出堆积数**——⭐ 但**只报不动盘**（两读并列处的自决，见 §9.6）--
        new_task(p5, "d2-001", A, "done2")
        rc, _ = run(p5, "cancel", "--group", "done2", "--id", "d2-001", "--by", A, "--why", "建错")
        check("（前置）`done2` 作废后整组已终局",
              (rc, prog(p5)[1]["groups"]["done2"]["terminated"]), (0, True))
        arc2 = tree_sig(p5 / "coop" / "archive")
        mid = prog(p5)[1]
        rc, o = run(p5, "group-new", "--name", "fresh", "--by", A)
        check("正控⑯ `group-new` 跑得通（rc）", rc, 0)
        check("正控⑯ ⭐ 它**点名**了堆积数（⛔ 不静默 —— 这是「不靠谁记得跑」的那条腿）",
              ("🧹" in o, "done2" in o), (True, True))
        check("正控⑯ ⛔ 但它**一个字节都没动盘**（组仍在主目录、归档区逐位未变）",
              ((p5 / "coop/done2").is_dir(), tree_sig(p5 / "coop" / "archive")), (True, arc2))
        now = prog(p5)[1]
        check("正控⑯ 报数这一腿 **L1 逐位不变**（⛔ 只报不动 ⇒ 读数不许动）",
              now["layer1"], mid["layer1"])
        check("正控⑯ 分母只按**新建的那个组**＋1（⛔ 归档标记那腿不动账）",
              (now["layer2"]["total"], now["layer2"]["terminated"]),
              (mid["layer2"]["total"] + 1, mid["layer2"]["terminated"]))
        # -- ⑦ 显式再搬一次：索引由**两行**组成（`done` 正常收口 ＋ `done2` 作废件）--
        rc, _ = run(p5, "archive", "--exec")
        itxt = idx.read_text(encoding="utf-8")
        check("正控⑯ 显式 `--exec` 把第二件也搬走（rc=0，主目录再无 `done2`）",
              (rc, (p5 / "coop/done2").exists()), (0, False))
        check("正控⑯ ⭐ 索引重算后**两行都在**（⛔ 不覆盖第一件）",
              [x in itxt for x in ("done-001", "d2-001")], [True, True])
        check("正控⑯ ⭐ 作废件那行点明**没有判决件**（⛔ 不静默印成「有判决」）",
              "作废件无判决" in itxt, True)
        check("正控⑯ 索引合计与现读一致（2 组 / 2 条 / 作废 1 条）",
              "**2** 组 · **2** 条（其中作废 **1** 条）" in itxt, True)
        # -- ⑧ 负控：计划 ⇢ 搬之间有人加条目 ⇒ 锁内重判，⛔ 不得把**在跑的组**关进归档区 --
        run(p5, "group-new", "--name", "zrace", "--by", A)
        new_task(p5, "zr-001", A, "zrace")
        run(p5, "cancel", "--group", "zrace", "--id", "zr-001", "--by", A, "--why", "建错")
        race_ctx = Coop.Ctx(argparse.Namespace(root=str(p5), ttl_min=None, json=False))
        race_plan = [item for item in Coop.archive_plan(race_ctx, argparse.Namespace())
                     if item[0] == "zrace"]
        check("（前置）终局的 `zrace` 进了归档计划", [n for n, _ in race_plan], ["zrace"])
        new_task(p5, "zr-002", A, "zrace")
        check("负控㉜ ⭐ 计划后 `zrace` 被加条目 ⇒ `archive_apply` **锁内重判**、跳过"
              "（⛔ 搬走它 = 把一条在跑的活关进坟墓）",
              (Coop.archive_apply(race_ctx, race_plan), (p5 / "coop/zrace").is_dir()),
              ((0, 1), True))

    # ══ 文档先行（`PROTOCOL.md::§3.1`）：`new` 的 `--doc` fail-closed ＋ 向后兼容 ══════════
    # ⭐ 单独一个夹具根 `p6`：加条目会改同组的分母，落在 p1 会把上面那些「组级读数」判据搅红
    #    （实测：同一块放进 p1 ⇒ 6 条既有判据因分母变化转红）。
    with tempfile.TemporaryDirectory(prefix="coop-selftest-doc-") as tmp6:
        p6 = Path(tmp6)
        boot(p6, "docs")
        check("夹具 p6 coop_init 落成（含 `coop/PROTOCOL.md`）",
              (p6 / "coop/PROTOCOL.md").is_file(), True)
        run(p6, "session-new", "--name", "alice", "--sid", A)
        check("最小建单省略所有可选字段与 `--doc` 仍成功",
              new_task(p6, "docs-001", A, "docs", minimal=True)[0], 0)
        check("显式 `--doc` 指向不存在的文件仍拒绝（rc）",
              new_task(p6, "docs-002", A, "docs", doc="docs/nope.md::某个锚点")[0], 2)
        check("显式 `--doc` 缺少锚点分隔符仍拒绝（rc）",
              new_task(p6, "docs-003", A, "docs", doc="coop/PROTOCOL.md")[0], 2)
        check("显式 `--doc` 缺路径仍拒绝（rc）",
              new_task(p6, "docs-004", A, "docs", doc="::某个锚点")[0], 2)
        check("可选信息缺失的条目仍成功登记，非法显式文档项未落 TODO",
              sorted(status(p6, "docs")["entries"]), ["docs-001"])
        check("被拒的可选文档项没有进日志",
              sum("docs-00" in l for l in raw_log(p6, "docs")), 1)
        check("显式合法 `--doc` 仍可登记", new_task(p6, "docs-005", A, "docs")[0], 0)
        _todo6 = (gdir(p6, "docs") / "TODO.md").read_text(encoding="utf-8")
        check("显式文档锚点行只写入填写它的条目",
              sum(l.startswith("- **文档锚点**：") for l in _todo6.splitlines()), 1)
        check("日志 `new` 事件仅对显式文档锚点记录 `doc` 字段",
              any(json.loads(l).get("op") == "new" and json.loads(l).get("doc")
                  for l in raw_log(p6, "docs")), True)
        rc, o = run(p6, "close", "--by", A, "--group", "docs", "--id", "docs-001")
        check("无 VERDICT 的任务可直接收口", rc, 0)
        check("直接收口输出明确标记未验证", "未验证收口" in o, True)
        _gd6 = prog(p6, "--group", "docs")[1]
        check("进度将直接收口单列为未验证、而非验证通过",
              (_gd6["unverified_ids"], _gd6["terminated"]), (["docs-001"], False))
        # ⭐ 向后兼容：把显式文档任务**降级成老条目**（TODO 行删掉 ＋ 日志摘掉 `doc` 字段）
        #    ⇒ `claim` 必须照常放行（⛔ 老条目不得因为新字段变得不可认领）
        _log6 = gdir(p6, "docs") / "LEASE.log"
        _log6.write_text("\n".join(
            json.dumps({k: v for k, v in json.loads(l).items() if k != "doc"}, ensure_ascii=False)
            if json.loads(l).get("id") == "docs-005" else l
            for l in _log6.read_text(encoding="utf-8").splitlines() if l.strip()) + "\n",
            encoding="utf-8")
        (gdir(p6, "docs") / "TODO.md").write_text(
            "\n".join(l for l in _todo6.splitlines()
                      if not l.startswith("- **文档锚点**：")) + "\n", encoding="utf-8")
        check("正控⑰ 老条目（无 `doc` 字段）仍可 `claim`（⛔ 不得变得不可认领）",
              run(p6, "claim", "--by", A, "--group", "docs", "--id", "docs-005")[0], 0)
        check("正控⑰ 老条目 `progress` 照常现算（⛔ 不因缺字段炸）",
              prog(p6, "--group", "docs")[0], 0)
        check("角色词出现在目标中不阻止登记",
              new_task(p6, "docs-006", A, "docs", minimal=True,
                       goal="builder 函数行为修复")[0], 0)

        # 并发争抢同一条目时，只能有一个 session 获得租约。
        run(p6, "session-new", "--name", "bob", "--sid", B)
        run(p6, "group-new", "--name", "race", "--by", A)
        check("（前置）并发认领夹具只需最小任务字段",
              new_task(p6, "race-001", A, "race", minimal=True)[0], 0)
        race_rcs = race_claim(p6, "race", "race-001", (A, B))
        check("负控 并发 claim 恰有一个获租、另一个因状态拒绝",
              sorted(race_rcs), [0, 4])
        check("负控 并发 claim 只向日志追加一个获租事件",
              ops(p6, "race").count("claim"), 1)
        check("正控 并发获租后的唯一状态持有者明确",
              status(p6, "race")["entries"]["race-001"]["state"], "in-flight")

        # 回收并代认领也必须原子串行；并发者不能同时拿到同一 generation。
        C = "carol-e5f6"
        run(p6, "session-new", "--name", "carol", "--sid", C)
        run(p6, "group-new", "--name", "reclaimrace", "--by", A)
        check("（前置）并发 reclaim 夹具任务创建",
              new_task(p6, "reclaimrace-001", A, "reclaimrace", minimal=True)[0], 0)
        check("（前置）并发 reclaim 夹具由原持有者认领",
              run(p6, "claim", "--group", "reclaimrace", "--id", "reclaimrace-001", "--by", A)[0], 0)
        old = time.time() - (30 * 60 + 300)
        os.utime(p6 / "coop" / "sessions" / A / "CARD.md", (old, old))
        before_ops = ops(p6, "reclaimrace")
        take_rcs = race_reclaim_take(p6, "reclaimrace", "reclaimrace-001", (B, C))
        check("负控 并发 reclaim --take 恰有一个获得新租约",
              sorted(take_rcs), [0, 4])
        reclaim_events = ops(p6, "reclaimrace")
        check("负控 并发 reclaim --take 只追加一条 reclaim 和一条 claim",
              (reclaim_events.count("reclaim") - before_ops.count("reclaim"),
               reclaim_events.count("claim") - before_ops.count("claim")), (1, 1))
        final_lease = status(p6, "reclaimrace")["entries"]["reclaimrace-001"]
        check("正控 并发 reclaim --take 只产生一个最终 owner/gen",
              (final_lease["state"], final_lease["gen"], final_lease["owner"] in (B, C)),
              ("in-flight", 3, True))

    # ══ 残留控制（⛔ 跑完不得留残留）══════════════════════════════════════════════════
    check("附加 残留控制：套件目录跑完逐位未变（无残留、无改写）", tree_sig(KIT), kit_before)

    # ══ `tree_sig` 的**量程**：运行时路径必须排、**协议/工具文本**必须留（`BUG-224` / `GAP-SICP-009`）
    # 射程自陈 = 「**套件**跑完目录逐位未变」，而量程从前是**整个 `coop/`** ⇒ 别的会话一认领
    # （写 `coop/<组>/LEASE.log` 等）就能把**正在跑**的自测打红，而那条红**不可归因**给被检改动。
    # ⭐ 两向：运行时路径改了 ⇒ **不变**；⛔ 反向必须**变** —— 否则这条控制已被排空成恒真子句。
    with tempfile.TemporaryDirectory() as _td:
        _t = Path(_td)
        (_t / "g1").mkdir()
        (_t / "tools").mkdir()
        (_t / "archive").mkdir()
        (_t / "checkpoints").mkdir()
        (_t / "handoffs").mkdir()
        for _rel in ("PROTOCOL.md", "SESSION.log", "g1/GOAL.md", "g1/LEASE.log", "g1/TODO.md",
                     "g1/WORKLOG.md", "g1/VERDICT-a.md", "tools/coop.py", "archive/old.md",
                     "checkpoints/c1.json", "handoffs/h1.json"):
            (_t / _rel).write_text("x", encoding="utf-8")
        _base = tree_sig(_t)
        for _rel, _label in (("g1/LEASE.log", "`<组>/LEASE.log`（认领/续约）"),
                             ("g1/TODO.md", "`<组>/TODO.md`"),
                             ("g1/WORKLOG.md", "`<组>/WORKLOG.md`"),
                             ("g1/VERDICT-a.md", "`<组>/VERDICT-*.md`（收口）"),
                             ("SESSION.log", "顶层 `SESSION.log`"),
                             ("checkpoints/c1.json", "`checkpoints/`（别的会话存检查点）"),
                             ("handoffs/h1.json", "`handoffs/`（别的会话登记交接件）")):
            (_t / _rel).write_text("y", encoding="utf-8")
            check(f"负控㉛ 运行时路径 {_label} 改动 ⇒ 签名**不变**"
                  f"（⛔ 否则别的会话一干活就把正在跑的自测打红）", tree_sig(_t), _base)
        for _rel, _label in (("PROTOCOL.md", "协议文本"), ("tools/coop.py", "工具代码"),
                             ("g1/GOAL.md", "组目标件"), ("archive/old.md", "归档区")):
            _keep = (_t / _rel).read_text(encoding="utf-8")
            (_t / _rel).write_text("z", encoding="utf-8")
            check(f"负控㉛ 反向：{_label} 改动 ⇒ 签名**必须变**"
                  f"（⛔ 证明这条控制没被排空成恒真子句）", tree_sig(_t) != _base, True)
            (_t / _rel).write_text(_keep, encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
