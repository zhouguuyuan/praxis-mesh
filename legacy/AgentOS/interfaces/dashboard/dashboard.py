"""只读 Web Dashboard：**排版 `interfaces/api` 的结果，不重算任何判据**。

⭐ 参考内容 §4.3：以后加 Dashboard 时也调用同一套业务接口，⛔ 不允许 CLI 能完成、Dashboard
却用另一套状态判断。因此本模块只做两件事：取 api 的返回值、把它渲染成一张静态页。
页面上每一个数字都来自 api 输出；api 说 `UNKNOWN`，页面就写 `UNKNOWN`，⛔ 不补 0。

第一版只读、离线（无外部字体/脚本），产物是单个 HTML 文件。
"""
from __future__ import annotations

import html
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from AgentOS.interfaces.api import api
from AgentOS.reality.runtime_tracing import tracing

SCHEMA = "agentos.dashboard/1"

_CSS = """
:root{--bg:#f4f5f7;--panel:#ffffff;--fg:#1d2330;--muted:#5b6472;--line:#d7dbe2;
--accent:#8a5a00;--ok:#1f6b45;--warn:#8a5a00;--crit:#a3242b;--chip:#eef0f4}
@media (prefers-color-scheme:dark){:root{--bg:#14171d;--panel:#1c2028;--fg:#e6e8ec;
--muted:#9aa3b2;--line:#2c323d;--accent:#e0a94a;--ok:#5cc38d;--warn:#e0a94a;
--crit:#ef7b80;--chip:#242a34}}
body{margin:0;background:var(--bg);color:var(--fg);
font:15px/1.55 system-ui,-apple-system,"Segoe UI","Noto Sans SC",sans-serif}
main{max-width:1080px;margin:0 auto;padding:24px 16px 48px}
h1{font-size:22px;margin:0 0 4px}h2{font-size:16px;margin:32px 0 10px}
.sub{color:var(--muted);font-size:13px}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px}
.tile{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:12px 14px}
.tile .k{color:var(--muted);font-size:12px;letter-spacing:.04em}
.tile .v{font-size:24px;font-variant-numeric:tabular-nums;margin-top:2px}
.tile .n{color:var(--muted);font-size:12px}
table{width:100%;border-collapse:collapse;background:var(--panel);
border:1px solid var(--line);border-radius:8px;overflow:hidden}
.wrap{overflow-x:auto}
th,td{text-align:left;padding:8px 10px;border-bottom:1px solid var(--line);
font-size:13px;font-variant-numeric:tabular-nums;white-space:nowrap}
th{color:var(--muted);font-weight:600}
tr:last-child td{border-bottom:0}
td.wrap-cell{white-space:normal;min-width:220px}
.pill{display:inline-block;padding:1px 8px;border-radius:999px;background:var(--chip);
font-size:12px;border:1px solid var(--line)}
.pill.ok{color:var(--ok)}.pill.warn{color:var(--warn)}.pill.crit{color:var(--crit)}
.pill.unknown{color:var(--muted);font-style:italic}
.alert{background:var(--panel);border:1px solid var(--line);border-left:4px solid var(--line);
border-radius:6px;padding:10px 12px;margin-bottom:8px}
.alert.HIGH{border-left-color:var(--crit)}.alert.MEDIUM{border-left-color:var(--warn)}
.next{color:var(--muted);font-size:12px;margin-top:4px;white-space:pre-wrap;word-break:break-all}
.empty{color:var(--muted);font-style:italic}
footer{margin-top:36px;color:var(--muted);font-size:12px}
"""


def build(root: str, repo_root: str, mission_id: str = "") -> dict[str, Any]:
    """取数与排版分离：这里只调用 api，⛔ 不读 Mission 文件、不自己算比例。"""
    view: dict[str, Any] = {
        "schema": SCHEMA,
        "report": api.observability_report(root, repo_root),
        "alerts": api.alerts(root, repo_root),
    }
    if mission_id:
        view["mission"] = api.mission_controller(root, repo_root, mission_id)
    # 只有 Mission 显式声明了这条 Edge 才会落事件；⛔ 本模块不伪造连接。
    tracing.record_consumption_for(
        "AgentOS/interfaces/api/api.py::observability_report",
        "AgentOS/interfaces/dashboard/dashboard.py::build",
        {"schema": SCHEMA, "mission_counts": view["report"].get("mission_counts", {}),
         "alert_counts": view["alerts"].get("counts", {})},
        root=root, repo_root=repo_root)
    return view


def _esc(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _ratio(row: Any) -> str:
    """api 的覆盖度对象 ⇒ 页面文字。状态非 KNOWN 或值为 None 时一律 UNKNOWN。"""
    if not isinstance(row, dict) or row.get("status") != "KNOWN" or row.get("coverage") is None:
        return "UNKNOWN"
    covered, denominator = row.get("covered"), row.get("denominator")
    suffix = f" ({covered}/{denominator})" if denominator is not None else ""
    return f"{row['coverage'] * 100:.1f}%{suffix}"


def _rate(row: Any) -> tuple[str, str]:
    if not isinstance(row, dict) or row.get("status") != "KNOWN" or row.get("rate") is None:
        return "UNKNOWN", "unknown"
    return f"{row['rate'] * 100:.1f}%", "ok"


def _status_pill(status: Any) -> str:
    status = "" if status is None else str(status)
    css = {"KNOWN": "ok", "ALIVE": "ok", "DONE": "ok"}.get(status)
    if status in ("UNKNOWN", "UNREADABLE", ""):
        css, status = "unknown", status or "UNKNOWN"
    elif status in ("HIGH", "ORPHAN", "BLOCKED"):
        css = "crit"
    return f'<span class="pill {css or ""}">{_esc(status)}</span>'


def _tile(label: str, value: Any, note: str = "") -> str:
    note_html = f'<div class="n">{_esc(note)}</div>' if note else ""
    return (f'<div class="tile"><div class="k">{_esc(label)}</div>'
            f'<div class="v">{_esc(value)}</div>{note_html}</div>')


def _anti_bureaucracy(report: dict) -> str:
    rows, audit = [], report.get("anti_bureaucracy") or {}
    labels = [("end_to_end_completion_rate", "端到端完成率"),
              ("evidence_coverage", "证据覆盖率"),
              ("false_completion_rate", "DONE-with-gaps 比例"),
              ("handoff_failure_rate", "交接失败率"),
              ("process_overhead", "流程总开销"),
              ("recovery_time", "恢复耗时"),
              ("reopened_issue_rate", "CLOSED 复开率"),
              ("unowned_dependency_count", "无主 Edge")]
    for key, label in labels:
        row = audit.get(key) or {}
        if row.get("rate") is not None:
            value, _ = _rate(row)
        elif row.get("count") is not None and row.get("status") == "KNOWN":
            value = str(row["count"])
        else:
            value = "UNKNOWN"
        rows.append(f"<tr><td>{_esc(label)}</td><td>{_esc(value)}</td>"
                    f"<td>{_status_pill(row.get('status'))}</td>"
                    f'<td class="wrap-cell">{_esc(row.get("reason") or "")}</td></tr>')
    return ('<div class="wrap"><table><thead><tr><th>指标</th><th>值</th>'
            '<th>状态</th><th>口径 / 为什么未知</th></tr></thead><tbody>'
            + "".join(rows) + "</tbody></table></div>")


def _missions(report: dict) -> str:
    rows = []
    for row in report.get("missions") or []:
        rows.append(
            "<tr>"
            f'<td>{_esc(row.get("mission_id"))}</td>'
            f'<td>{_status_pill(row.get("status"))}</td>'
            f'<td>{_esc(row.get("gaps"))}</td>'
            f'<td>{_esc(_ratio(row.get("ownership_coverage")))}</td>'
            f'<td>{_esc(_ratio(row.get("implementation_coverage")))}</td>'
            f'<td>{_esc(_ratio(row.get("runtime_coverage")))}</td>'
            f'<td>{_status_pill(row.get("owner_liveness"))}</td>'
            "</tr>")
    if not rows:
        return '<p class="empty">当前没有 Mission 记录。</p>'
    return ('<div class="wrap"><table><thead><tr><th>Mission</th><th>状态</th><th>缺口</th>'
            '<th>Owner 覆盖</th><th>实现覆盖</th><th>运行覆盖</th><th>Owner 存活</th>'
            "</tr></thead><tbody>" + "".join(rows) + "</tbody></table></div>")


def _alerts(alerts: dict) -> str:
    items = alerts.get("alerts") or []
    if not items:
        return '<p class="empty">当前没有告警。</p>'
    blocks = []
    for item in items:
        blocks.append(
            f'<div class="alert {_esc(item.get("severity"))}">'
            f'<span class="pill">{_esc(item.get("severity"))}</span> '
            f'<strong>{_esc(item.get("kind"))}</strong> {_esc(item.get("detail"))}'
            f'<div class="next">{_esc(item.get("next"))}</div></div>')
    return "".join(blocks)


def _mission(controller: dict) -> str:
    """单个 Mission 的推进视图：状态、推荐转换与缺口逐条列出（含 owner）。"""
    rows = []
    for gap in controller.get("gaps") or []:
        rows.append(
            "<tr>"
            f'<td>{_esc(gap.get("kind"))}</td>'
            f'<td>{_esc(gap.get("edge") or gap.get("task") or gap.get("path") or "")}</td>'
            f'<td class="wrap-cell">{_esc(gap.get("detail"))}</td>'
            f'<td>{_esc(gap.get("owner") or "UNKNOWN")}</td>'
            "</tr>")
    table = ('<p class="empty">当前没有缺口。</p>' if not rows else
             '<div class="wrap"><table><thead><tr><th>缺口</th><th>对象</th>'
             '<th>说明</th><th>Owner</th></tr></thead><tbody>'
             + "".join(rows) + "</tbody></table></div>")
    return (f'<h2>Mission {_esc(controller.get("mission_id"))} · '
            f'{_status_pill(controller.get("status"))} '
            f'<span class="sub">{_esc(controller.get("recommendation_basis"))}</span></h2>'
            f'{table}')


def render(view: dict[str, Any], *, generated_at: str = "") -> str:
    report = view.get("report") or {}
    alerts = view.get("alerts") or {}
    counts = report.get("mission_counts") or {}
    audit = report.get("anti_bureaucracy") or {}
    generated_at = generated_at or datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    e2e, _ = _rate(audit.get("end_to_end_completion_rate") or {})
    evidence, _ = _rate(audit.get("evidence_coverage") or {})
    unowned = audit.get("unowned_dependency_count") or {}
    unowned_value = (str(unowned["count"]) if unowned.get("status") == "KNOWN"
                     and unowned.get("count") is not None else "UNKNOWN")
    alert_counts = alerts.get("counts") or {}
    mission_section = _mission(view["mission"]) if view.get("mission") else ""
    tiles = "".join([
        _tile("Mission 总数", counts.get("total", "UNKNOWN")),
        _tile("DONE", counts.get("done", "UNKNOWN"),
              f"其中带当前缺口 {counts.get('blocked_with_gaps', 'UNKNOWN')}"),
        _tile("端到端完成率", e2e),
        _tile("证据覆盖", evidence),
        _tile("无主 Edge", unowned_value,
              f"分母 {unowned.get('denominator', 'UNKNOWN')}"),
        _tile("HIGH 告警", alert_counts.get("HIGH", "UNKNOWN")),
    ])
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>AgentOS 运行视图</title>
<style>{_CSS}</style></head>
<body><main>
<h1>AgentOS 运行视图</h1>
<div class="sub">生成于 {_esc(generated_at)}；只读视图，数据全部来自 <code>interfaces/api</code>，
本页不重算判据。</div>
<div class="tiles" style="margin-top:16px">{tiles}</div>
<h2>告警</h2>{_alerts(alerts)}
{mission_section}
<h2>Mission 覆盖</h2>{_missions(report)}
<h2>反官僚流程审计</h2>{_anti_bureaucracy(report)}
<footer>{_esc(report.get("boundary") or "")}<br>
⛔ 未知一律显示 UNKNOWN，不折成 0；本页不作验收判决，也不给 Agent 排名。</footer>
</main></body></html>
"""


def write(root: str, repo_root: str, out_path: str, mission_id: str = "") -> dict[str, Any]:
    view = build(root, repo_root, mission_id)
    path = Path(out_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    page = render(view)
    path.write_text(page, encoding="utf-8")
    return {"schema": SCHEMA, "path": str(path), "bytes": len(page.encode("utf-8")),
            "mission_count": (view["report"].get("mission_counts") or {}).get("total"),
            "alert_counts": view["alerts"].get("counts", {})}
