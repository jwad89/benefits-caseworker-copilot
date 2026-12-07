"""Static eval dashboard: one page, no scripts, nothing loaded from the network.

Each threshold is a row. Rates (0..1) get a thin bar with the threshold drawn as
a tick, so the distance to the bar is visible. Counts and latency are shown as
numbers. Pass and miss always carry a word and a symbol, never color alone.
Every string from the report goes through html.escape.
"""
from __future__ import annotations

import html
from pathlib import Path

CSS = """
:root{--surface:#fff;--page:#f9f9f9;--ink:#191919;--ink2:#666;--grid:#e7e7e7;--base:#c2c2c2;
--series:#257de0;--good:#0aac23;--bad:#dc3c3d;--border:rgba(11,11,11,.10)}
@media (prefers-color-scheme: dark){:root{--surface:#191919;--page:#0b0b0b;--ink:#efefef;--ink2:#9c9c9c;
--grid:#303030;--base:#474747;--series:#338ced;--border:rgba(255,255,255,.10)}}
*{box-sizing:border-box}body{margin:0;background:var(--page);color:var(--ink);
font:15px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:980px;margin:0 auto;padding:24px 16px 48px}
h1{font-size:22px;margin:0 0 4px}h2{font-size:17px;margin:28px 0 8px}
.sub{color:var(--ink2);margin:0 0 16px}
.tiles{display:flex;gap:12px;flex-wrap:wrap;margin:16px 0}
.tile{background:var(--surface);border:1px solid var(--border);border-radius:8px;padding:12px 16px;min-width:150px}
.tile b{display:block;font-size:26px}.tile span{color:var(--ink2);font-size:13px}
table{width:100%;border-collapse:collapse;background:var(--surface);border:1px solid var(--border);border-radius:8px}
th,td{text-align:left;padding:8px 12px;border-bottom:1px solid var(--grid);vertical-align:middle}
th{color:var(--ink2);font-weight:600;font-size:13px}
td.num{font-variant-numeric:tabular-nums;white-space:nowrap}
.bar{position:relative;height:10px;width:220px;max-width:40vw;background:var(--grid);border-radius:4px}
.bar i{position:absolute;left:0;top:0;bottom:0;background:var(--series);border-radius:0 4px 4px 0}
.bar u{position:absolute;top:-4px;bottom:-4px;width:2px;background:var(--ink)}
.ok{color:var(--good);font-weight:600}.miss{color:var(--bad);font-weight:600}
.small{font-size:13px;color:var(--ink2)}
.scroll{overflow-x:auto}
@media (max-width:640px){.viz{display:none}th,td{padding:6px 8px;font-size:13px}}
"""


def _e(s) -> str:
    return html.escape(str(s), quote=True)


def _fmt(v, metric: str = "") -> str:
    if isinstance(v, float):
        return f"{v:,.1f}" if metric.endswith("_ms") else f"{v:.3f}"
    return _e(v)


def _is_rate(t) -> bool:
    return isinstance(t["threshold"], (int, float)) and 0 < t["threshold"] <= 1 and "ms" not in t["metric"]


def _row(suite: str, t: dict) -> str:
    status = ('<span class="ok">&#10003; PASS</span>' if t["passed"]
              else '<span class="miss">&#10007; MISS</span>')
    tip = _e(f"{suite}.{t['metric']}: {_fmt(t['value'])} against a threshold of {t['threshold']}")
    if t["value"] is None:   # e.g. an English metric in an Arabic-only run
        status = '<span class="miss">not measured</span>'
        viz = f'<span class="small" title="{tip}">limit {_e(t["threshold"])}</span>'
    elif _is_rate(t):
        v = max(0.0, min(1.0, float(t["value"])))
        viz = (f'<div class="bar" title="{tip}" role="img" aria-label="{tip}">'
               f'<i style="width:{v * 100:.1f}%"></i><u style="left:calc({t["threshold"] * 100:.1f}% - 1px)"></u></div>')
    else:
        viz = f'<span class="small" title="{tip}">limit {_e(t["threshold"])}</span>'
    return (f"<tr><td>{_e(suite)}</td><td>{_e(t['metric'])}</td><td>{status}</td>"
            f"<td class=num>{_fmt(t['value'], t['metric'])}</td>"
            f"<td class=num>{_e(t['threshold'])}</td><td class=viz>{viz}</td></tr>")


def _qa_misses(qa: dict, limit: int = 40) -> str:
    rows = []
    for it in qa.get("items", []):
        if it.get("in_scope") and not it.get("hit_at_3"):
            why = "abstained" if it.get("abstained") else "right section not in top 3"
        elif not it.get("in_scope") and not it.get("abstention_correct", True):
            why = "answered an off-topic question"
        elif it.get("in_scope") and it.get("abstained"):
            why = "abstained"
        else:
            continue
        rows.append(f"<tr><td>{_e(it['id'])}</td><td>{_e(it.get('lang', ''))}</td>"
                    f"<td>{_e(it.get('question', ''))}</td><td>{_e(why)}</td></tr>")
    if not rows:
        return ""
    more = f'<p class="small">{len(rows) - limit} more in the JSON report.</p>' if len(rows) > limit else ""
    return ("<h2>Policy Q&amp;A items that missed</h2><table><tr><th>id</th><th>lang</th><th>question</th>"
            "<th>what happened</th></tr>" + "".join(rows[:limit]) + "</table>" + more)


def _doc_cases(docs: dict) -> str:
    rows = []
    for c in docs.get("cases", []):
        missed = sorted(set(c.get("expected", [])) - set(c.get("raised", [])))
        if not missed:
            continue
        routed = c.get("routed_to_person") or []
        rows.append(f"<tr><td>{_e(c.get('case', ''))}</td><td>{_e(', '.join(missed))}</td>"
                    f"<td>{_e('yes (' + ', '.join(routed) + ')' if routed else 'no')}</td></tr>")
    if not rows:
        return ""
    return ("<h2>Document cases with a missed flag</h2><table><tr><th>case</th><th>missed</th>"
            "<th>sent to a person anyway</th></tr>" + "".join(rows) + "</table>")


def render(report: dict, source: str = "reports/eval_latest.json") -> str:
    rows, total, missed = [], 0, 0
    for name, suite in report.get("suites", {}).items():
        for t in suite.get("thresholds", []):
            rows.append(_row(name, t))
            total += 1
            missed += 0 if t["passed"] else 1
    suites = report.get("suites", {})
    split = report.get("split")
    tiles = (f'<div class="tiles"><div class="tile"><b>{total - missed} / {total}</b><span>thresholds met</span></div>'
             f'<div class="tile"><b>{missed}</b><span>missed</span></div>'
             f'<div class="tile"><b>{len(suites)}</b><span>suites run</span></div></div>')
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>Benefits Caseworker Copilot: eval results</title><style>{CSS}</style></head>
<body><main>
<h1>Eval results</h1>
<p class="sub">Generated {_e(report.get('generated_at', ''))}. Data: {_e(report.get('data', ''))}.
{_e(f'Policy Q&A split: {split}.') if split else ''} {missed} of {total} thresholds missed.
Thresholds were set before the code existed and have not been lowered.</p>
{tiles}
<div class=scroll><table><tr><th>suite</th><th>metric</th><th>status</th><th>value</th><th>threshold</th><th class=viz>against threshold</th></tr>
{''.join(rows)}</table></div>
<p class="small">Bars: blue fill is the measured rate, the dark tick is the threshold. Latency and counts are
shown as numbers. Full per-item data: {_e(source)}.</p>
{_qa_misses(suites.get('qa', {}))}
{_doc_cases(suites.get('documents', {}))}
</main></body></html>
"""


def write_dashboard(report: dict, path, source: str = "reports/eval_latest.json") -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render(report, source), encoding="utf-8")
    return path
