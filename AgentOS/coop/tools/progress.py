#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""进度条 · 现算（工具中立 · 只用标准库）。

    python3 tools/progress.py [--root <项目根>] [--group <组名>] [--verbose] [--json]

⭐ **态的唯一来源 = 各组 `<组>/LEASE.log`**（⛔ 不读 `TODO.md` 里手写的任何状态字、⛔ 不读散文）。
   `TODO.md` 只提供**分母**（条目定义）与「遗留态行」告警。
   ⇒ **没跑 `coop.py claim` 就等于没认领**（对话里说「我拿了」不算）—— 这正是本协议要治的假绿。

**三层读数**（⛔ 不得塌并成一层）：

    L1 工单层 = 已收口工单 / 全部工单        —— 「施工队干到哪了」
    L2 组层   = 已终止组 / 总组数            —— 「组织轴走到哪了」（终止条件见 `PROTOCOL.md::§6`）
    L3 第三层 = **项目自定义**（可选）        —— `<coop>/L3.tsv` 存在时才印；⛔ 未配置时印 `——`，
                 ⛔ **不得印成 0/0 或 100%**（空分母被读成「已完成」是本协议点名要治的假绿）。

另印四类**运维读数**（各自带分母，⛔ 不相减）：租约过期数 / 会话池存活数 / 邮箱积压 / 降级收口数。
⚠️ **0 条目的组 ⛔ 不算已完成**，记 `⚠️ 无条目`。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cooplib as C  # noqa: E402


def group_report(coop: Path, gdir: Path, ttl: float) -> dict:
    """一个组的现算读数。⭐ 三条终止判据**各能单独为假**（⛔ 缺一即不终止，⛔ 不合并成一条）。"""
    entries = C.parse_todo(gdir / "TODO.md")
    d = C.entry_states(coop, gdir, ttl)
    states = d["states"]
    buckets = {b: 0 for b in C.BUCKETS}
    types = {t: 0 for t in C.WORK_TYPES}
    rows: list[dict] = []
    expired, degraded, legacy = [], [], []
    for e in entries:
        r = states.get(e["id"]) or C._blank(e["id"])
        lv = r.get("lease") or C.lease_view(coop, r, ttl)
        b = C.classify(r["state"])
        buckets[b] = buckets.get(b, 0) + 1
        for t in e["types"]:
            types[t] += 1
        if lv.get("expired"):
            expired.append(e["id"])
        if r.get("degraded"):
            degraded.append(e["id"])
        if e.get("legacy_state"):
            legacy.append(e["id"])
        verdict = r.get("verdict")
        verified = bool(r.get("verified") and verdict and (gdir / verdict).is_file())
        rows.append({"id": e["id"], "state": r["state"], "bucket": b, "owner": r.get("owner"),
                     "gen": r["gen"], "expired": bool(lv.get("expired")),
                     "verified": verified,
                     "why": lv.get("why", ""), "consumer": e.get("consumer"),
                     "legacy_state": e.get("legacy_state")})
    orphan = sorted(set(states) - {e["id"] for e in entries})
    closed = [e["id"] for e in entries if C.classify((states.get(e["id"]) or C._blank(e["id"]))["state"]) == "closed"]
    unverified = [r["id"] for r in rows
                  if r["bucket"] == "closed" and not r["verified"]
                  and not C.is_void(r["state"])]
    # ⭐ 作废件（`#void`）**算收口但豁免判决件**：它没有判决可交（⛔ 也不许拿一份假判决来凑）。
    #    ⛔ 豁免必须**显式单列印出**（`void_ids`）—— 静默豁免就是把「没做」印成「做完了」。
    void_ids = [i for i in closed
                if C.is_void((states.get(i) or C._blank(i))["state"])]
    no_verdict = [i for i in closed
                  if i not in void_ids and not (gdir / f"VERDICT-{i}.md").is_file()]
    open_like = [r["id"] for r in rows if r["bucket"] != "closed"]
    reasons: list[str] = []
    if not entries:
        reasons.append("无条目（⚠️ 0 条目 = **没登记**，⛔ 不是已完成）")
    if open_like:
        reasons.append(f"{len(open_like)} 条未收口：" + _ids(open_like))
    if expired:
        reasons.append(f"{len(expired)} 条租约已过期（⛔ 挂账）：" + _ids(expired))
    return {"dir": str(gdir), "total": len(entries), "closed": len(closed), "buckets": buckets,
            # ⭐ 归档标记：组**整体**搬进 `<coop>/archive/` 后仍在分母里（⛔ 只搬目录不移账）。
            "archived": C.is_archived(gdir),
            "types": types, "rows": rows, "ids": {b: [r["id"] for r in rows if r["bucket"] == b]
                                                 for b in C.BUCKETS},
            "reasons": reasons, "terminated": not reasons,
            "bad_lines": d["bad_lines"], "n_events": d["n_events"], "orphan_log_ids": orphan,
            "expired": expired, "degraded": degraded, "unverified_ids": unverified,
            "no_verdict_ids": no_verdict, "legacy_state_ids": legacy,
            "void_ids": void_ids,
            "unknown_ops": sum(r.get("n_unknown_op", 0) for r in states.values())}


def _ids(xs: list[str], n: int = 6) -> str:
    return ", ".join(xs[:n]) + ("…" if len(xs) > n else "")


def read_l3(coop: Path) -> dict | None:
    """**项目自定义**的第三层：`<coop>/L3.tsv`，逐行 `id<TAB>状态`（`#` 行与表头行忽略）。

    ⛔ 本器**不理解**该层语义，只现算「状态以 `closed` 开头的行 / 全部行」。
    ⛔ 文件不存在 ⇒ `None`（印 `——`），**不得**印成 0/0 或 100%。
    """
    f = coop / "L3.tsv"
    if not f.is_file():
        return None
    rows = []
    for line in f.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        parts = [p.strip() for p in s.split("\t")]
        if len(parts) < 2 or parts[1].lower() in ("状态", "status", "state"):
            continue
        rows.append(parts)
    closed = sum(1 for p in rows if p[1].lower().startswith("closed"))
    return {"file": str(f), "closed": closed, "total": len(rows),
            "frac": (closed / len(rows)) if rows else None}


def build_report(root: Path, ttl: float) -> dict:
    coop = C.resolve_coop(root)
    if coop is None:
        return {"error": "找不到过程件目录（`<root>/coop` 或直接给 coop 目录）"}
    groups = {g.name: group_report(coop, g, ttl) for g in C.list_groups(coop)}
    l1t = sum(g["total"] for g in groups.values())
    l1c = sum(g["closed"] for g in groups.values())
    l2t = len(groups)
    l2x = sum(1 for g in groups.values() if g["terminated"])
    beats = C.list_beacons(coop)
    alive = C.alive_sessions(coop, ttl)
    boxes = C.list_boxes(coop)
    return {
        "root": str(root), "coop_dir": str(coop), "ttl_min": ttl, "error": None,
        "layer1": {"closed": l1c, "total": l1t, "frac": (l1c / l1t) if l1t else None},
        "layer2": {"terminated": l2x, "total": l2t, "frac": (l2x / l2t) if l2t else None},
        "layer3": read_l3(coop), "groups": groups,
        "ops": {
            "expired_leases": sum(len(g["expired"]) for g in groups.values()),
            "degraded_closed": sum(len(g["degraded"]) for g in groups.values()),
            "unverified_closed": sum(len(g["unverified_ids"]) for g in groups.values()),
            "legacy_state_lines": sum(len(g["legacy_state_ids"]) for g in groups.values()),
            "bad_log_lines": sum(g["bad_lines"] for g in groups.values()),
            "orphan_log_ids": sum(len(g["orphan_log_ids"]) for g in groups.values()),
            "void_entries": sum(len(g["void_ids"]) for g in groups.values()),
            "unknown_ops": sum(g["unknown_ops"] for g in groups.values()),
            # ⚠️ `sessions_alive` 只看名片 mtime；`sessions_ended` 只看 `SESSION.log` 行序。
            #    两者是**正交的维**（⛔ 不相减、⛔ 不合并成一个「在用会话数」）。
            "sessions_ended": len(C.ended_sessions(coop)),
            "sessions_total": len(beats), "sessions_alive": len(alive),
            "mail_unread": sum(C.mail_count(coop, b)["inbox"] for b in boxes),
            "mail_overdue": sum(C.mail_count(coop, b)["overdue"] for b in boxes),
            "mail_box_total": len(boxes),
        },
        "sessions": [{"session": b["session"], "item": (b["card"] or {}).get("item"),
                      "roles": (b["card"] or {}).get("roles"),
                      "age_min": (C.now() - b["mtime"]) / 60,
                      "alive": C.now() - b["mtime"] <= ttl * 60,
                      "ended": b["session"] in C.ended_sessions(coop)} for b in beats],
    }


def bar(frac: float | None, width: int = 20) -> str:
    if frac is None:
        return "—" * width
    n = max(0, min(width, round(frac * width)))
    return "█" * n + "░" * (width - n)


def _pct(frac: float | None) -> str:
    return "  ——  " if frac is None else f"{frac * 100:5.1f}%"


def render(rep: dict, only: str | None, verbose: bool) -> list[str]:
    if rep["error"]:
        return [f"⛔ {rep['error']}"]
    out = [f"coop 目录 = {rep['coop_dir']}　租约 TTL = {rep['ttl_min']:g} 分钟"
           f"（⭐ 态的唯一来源 = 各组 `LEASE.log`；⛔ TODO.md 里手写的状态字不算数）", ""]
    for name in ([only] if only else sorted(rep["groups"])):
        g = rep["groups"][name]
        frac = (g["closed"] / g["total"]) if g["total"] else None
        out.append(f"{name:<24} [{bar(frac)}] {_pct(frac)}  {g['closed']}/{g['total']} 收口"
                   # ⭐ 归档组仍在分母里：⛔ 不许读成「这组没了」
                   + ("  📦 已归档（`archive/`，⭐ 一件未删）" if g.get("archived") else "")
                   + ("" if g["total"] else "  ⚠️ 无条目（= 没登记，⛔ 不是已完成）"))
        cells = " · ".join(f"{k} {g['buckets'][k]}" for k in C.BUCKETS if g["buckets"][k])
        out.append(f"{'':<24}   {cells or '（空）'}")
        if any(g["types"].values()):
            out.append(f"{'':<24}   类： " + " · ".join(f"{t} {g['types'][t]}" for t in C.WORK_TYPES))
        if g["terminated"]:
            out.append(f"{'':<24}   ✅ 组级终止：是")
        else:
            out.append(f"{'':<24}   ⛔ 组级终止：否 —— " + "；".join(g["reasons"]))
        if g["void_ids"]:
            out.append(f"{'':<24}   ⚠️ 作废件 {len(g['void_ids'])} 条（`#void`：算收口、"
                       f"**豁免判决件**）：" + _ids(g["void_ids"]))
        if g["unknown_ops"]:
            out.append(f"{'':<24}   ⚠️ 不认识的事件 {g['unknown_ops']} 条"
                       f"（⭐ 已跳过并计数，⛔ 未静默当无操作）")
        if g["unverified_ids"]:
            out.append(f"{'':<24}   ⚠️ 未验证收口 {len(g['unverified_ids'])} 条（已收口但不计作验证通过）："
                       + _ids(g["unverified_ids"]))
        if g["legacy_state_ids"]:
            out.append(f"{'':<24}   ⚠️ `TODO.md` 残留态行 {len(g['legacy_state_ids'])} 处"
                       f"（v2 起**不算数**）：" + _ids(g["legacy_state_ids"]))
        if g["bad_lines"]:
            out.append(f"{'':<24}   ⚠️ 日志坏行 {g['bad_lines']} 行（⭐ 已跳过并计数）")
        if g["orphan_log_ids"]:
            out.append(f"{'':<24}   ⚠️ 日志里有点不到条目的 id：" + _ids(g["orphan_log_ids"]))
        if verbose:
            for r in g["rows"]:
                flag = "⚠️ 租约过期" if r["expired"] else ""
                own = f"　持有 {r['owner']}·gen{r['gen']}" if r["owner"] else ""
                out.append(f"{'':<26}   {r['id']:<12} {r['state']:<14}{own} {flag}")
    if not only:
        l1, l2, l3, o = rep["layer1"], rep["layer2"], rep["layer3"], rep["ops"]
        out += ["",
                f"[L1 工单层] [{bar(l1['frac'])}] {_pct(l1['frac'])}  {l1['closed']}/{l1['total']} 收口",
                f"[L2 组层  ] [{bar(l2['frac'])}] {_pct(l2['frac'])}  {l2['terminated']}/{l2['total']} 组终止"]
        if l3 is None:
            out.append("[L3 第三层] ——（**未配置**：本层由项目自定义，见 `PROTOCOL.md::§11`）")
        else:
            out.append(f"[L3 第三层] [{bar(l3['frac'])}] {_pct(l3['frac'])}  {l3['closed']}/{l3['total']}"
                       f"（`{l3['file']}`）")
        out += ["",
                f"[运维读数] 租约过期 {o['expired_leases']}　未验证收口 {o['unverified_closed']}　"
                f"作废件 {o['void_entries']}　遗留态行 {o['legacy_state_lines']}　"
                f"日志坏行 {o['bad_log_lines']}　日志孤儿 id {o['orphan_log_ids']}　"
                f"不认识的事件 {o['unknown_ops']}",
                f"[会话池  ] 存活 {o['sessions_alive']}/{o['sessions_total']}　"
                f"已注销 {o['sessions_ended']}（⭐ 两维正交：活=名片 mtime，注销=SESSION.log 行序）",
                f"[邮箱    ] 会话 {o['mail_box_total']} 个　未读 {o['mail_unread']}　"
                f"超期未读 {o['mail_overdue']}（一消息一文件）"]
        for s in rep["sessions"]:
            out.append(f"{'':<11} {'🟢' if s['alive'] else '⚫'} {s['session']:<20}"
                       f" 心跳落后 {s['age_min']:.1f} 分钟　当前 {s['item'] or '—'}"
                       f"　角色 {'/'.join(s['roles'] or ['—'])}"
                       + ("　⏹ 已注销" if s.get("ended") else ""))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="协作进度条（态从各组 LEASE.log 现算）")
    ap.add_argument("--root", default=".", help="项目根（默认当前目录；给 coop 目录本身也认）")
    ap.add_argument("--group", help="只看某一组")
    ap.add_argument("--verbose", action="store_true", help="逐条列出")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--ttl-min", type=float, default=None)
    args = ap.parse_args(argv)

    rep = build_report(Path(args.root).resolve(), C.ttl_min(args.ttl_min))
    if rep["error"]:
        print(f"⛔ {rep['error']}", file=sys.stderr)
        return 2
    if args.group:
        if args.group not in rep["groups"]:
            print(f"⛔ 无此组：{args.group}（现有：{', '.join(sorted(rep['groups'])) or '（无）'}）",
                  file=sys.stderr)
            return 2
        if args.json:
            print(json.dumps({"group": args.group, **rep["groups"][args.group]},
                             ensure_ascii=False, indent=2, sort_keys=True))
            return 0
    elif args.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    print("\n".join(render(rep, args.group, args.verbose)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
