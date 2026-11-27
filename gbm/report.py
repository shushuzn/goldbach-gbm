"""HTML 报告：把台账、设备可行性、题单快照汇总成一页，便于复核"为什么这么选"。"""

from __future__ import annotations

import html
import time
from pathlib import Path

from . import config
from .board import Gap, counts, open_gaps
from .probe import Device, human_seconds
from .rank import Scored

CSS = """
:root { --bg:#f7f8fa; --card:#ffffff; --ink:#1d2129; --muted:#61666d; --line:#e3e6eb;
        --red:#c0392b; --green:#1e7d43; --amber:#9a6700; }
body { background:var(--bg); color:var(--ink); margin:0;
       font-family:-apple-system,"Segoe UI","Microsoft YaHei",sans-serif; }
.wrap { max-width:1080px; margin:0 auto; padding:28px 20px 60px; }
h1 { font-size:22px; margin:0 0 4px; }
h2 { font-size:15px; margin:28px 0 10px; color:var(--muted); letter-spacing:.04em; }
.sub { color:var(--muted); font-size:13px; }
.card { background:var(--card); border:1px solid var(--line); border-radius:10px;
        padding:16px 18px; margin-top:12px; }
table { width:100%; border-collapse:collapse; font-size:13px; }
th, td { text-align:left; padding:7px 8px; border-bottom:1px solid var(--line); vertical-align:top; }
th { color:var(--muted); font-weight:600; font-size:12px; }
td.num, th.num { text-align:right; font-variant-numeric:tabular-nums; }
.tag { display:inline-block; padding:1px 7px; border-radius:999px; font-size:11px; border:1px solid; }
.ok { color:var(--green); border-color:var(--green); }
.bad { color:var(--red); border-color:var(--red); }
.warn { color:var(--amber); border-color:var(--amber); }
code { background:#f0f2f5; padding:1px 5px; border-radius:4px; font-size:12px; }
.kv { display:grid; grid-template-columns:180px 1fr; gap:6px 14px; font-size:13px; }
.mono { font-family:ui-monospace,Consolas,monospace; font-size:12px; }
"""


def _tag(text: str, css: str) -> str:
    return f'<span class="tag {css}">{html.escape(text)}</span>'


def render_device(dev: Device, feas: dict) -> str:
    rows = [
        ("主机", f'{dev.host} / {dev.os_name}'),
        ("核心 / 逻辑 CPU", f"{dev.cores} / {dev.logical_cpus}"),
        ("内存", f"总 {dev.ram_gb} GiB，可用 {dev.ram_available_mb} MiB"),
        ("交换分区", f"{dev.swap_total_mb} MiB"),
        ("磁盘余量", f"{dev.disk_free_gb} GiB"),
    ]
    kv = "".join(f"<div>{html.escape(k)}</div><div>{html.escape(v)}</div>" for k, v in rows)
    verdict_css = {"ok": "ok", "degraded": "warn", "blocked": "bad"}.get(feas["verdict"], "warn")
    feas_rows = [
        ("判定", feas["verdict"]),
        ("规模（内核单元）", f'{feas["cells"]:,}'),
        ("预计耗时", human_seconds(feas["estimated_seconds"])),
        ("假设吞吐", f'{feas["assumed_cells_per_sec"]:,.0f} 单元/秒'),
        ("建议", feas["recommendation"]),
    ]
    kv2 = "".join(f"<div>{html.escape(k)}</div><div>{html.escape(v)}</div>" for k, v in feas_rows)
    reasons = "".join(f"<li>{html.escape(r)}</li>" for r in feas["reasons"]) or "<li>无</li>"
    return f"""
<div class="card">
  <div class="kv">{kv}</div>
</div>
<div class="card">
  <div style="margin-bottom:8px">可行性 {_tag(feas['verdict'], verdict_css)}</div>
  <div class="kv">{kv2}</div>
  <ul class="sub" style="margin:10px 0 0">{reasons}</ul>
</div>"""


def render_ranking(rows: list[Scored]) -> str:
    if not rows:
        return '<div class="card sub">无排序结果</div>'
    head = (
        "<tr><th>引理</th><th class='num'>分值</th><th class='num'>评分</th>"
        "<th>迁移来源</th><th class='num'>行数</th><th>判断</th></tr>"
    )
    body = []
    for r in rows:
        fill = "" if not r.sibling_lines else f'{r.sibling_lines}'
        body.append(
            "<tr>"
            f"<td class='mono'>{html.escape(r.gap.id)}</td>"
            f"<td class='num'>{r.gap.points}</td>"
            f"<td class='num'>{r.score:.2f}</td>"
            f"<td class='mono sub'>{html.escape(r.sibling or '—')}</td>"
            f"<td class='num'>{fill or '—'}</td>"
            f"<td class='sub'>{html.escape(r.note or '—')}</td>"
            "</tr>"
        )
    return f'<div class="card"><table>{head}{"".join(body)}</table></div>'


def render_events(events: list[dict]) -> str:
    if not events:
        return '<div class="card sub">台账为空</div>'
    head = (
        "<tr><th>时间</th><th>类型</th><th>对象</th><th>状态</th>"
        "<th class='num'>耗时</th><th class='num'>峰值 MiB</th><th class='num'>CPU %</th></tr>"
    )
    body = []
    for e in events:
        css = {"ok": "ok", "error": "bad", "thrashing": "bad", "timeout": "bad"}.get(
            e.get("status", ""), "warn"
        )
        body.append(
            "<tr>"
            f"<td class='mono'>{time.strftime('%m-%d %H:%M:%S', time.localtime(e['ts']))}</td>"
            f"<td>{html.escape(e['kind'])}</td>"
            f"<td class='mono sub'>{html.escape(e['ref'])}</td>"
            f"<td>{_tag(e['status'] or '-', css)}</td>"
            f"<td class='num'>{e['wall_s']:.1f}s</td>"
            f"<td class='num'>{e['peak_mb']:.0f}</td>"
            f"<td class='num'>{e['cpu_pct']:.0f}</td>"
            "</tr>"
        )
    return f'<div class="card"><table>{head}{"".join(body)}</table></div>'


def build_html(
    dev: Device,
    feas: dict,
    gaps: list[Gap],
    board_counts: dict,
    ranking: list[Scored],
    events: list[dict],
    title: str = "Goldbach 仓库流程报告",
) -> str:
    opened = open_gaps(gaps)
    top = opened[0] if opened else None
    summary = (
        f"已发布 {board_counts.get('published', '?')} 条，已通过 {board_counts.get('accepted', '?')} 条，"
        f"未解 {board_counts.get('open', len(opened))} 条。最高未解分值 "
        + (f"{top.points}（<code>{html.escape(top.id)}</code>）" if top else "无")
    )
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>{html.escape(title)}</title><style>{CSS}</style></head>
<body><div class="wrap">
<h1>{html.escape(title)}</h1>
<div class="sub">生成于 {time.strftime('%Y-%m-%d %H:%M:%S')} · {summary}</div>

<h2>设备与可行性</h2>
{render_device(dev, feas)}

<h2>候选排序（分值 x 可推进性）</h2>
{render_ranking(ranking)}

<h2>台账</h2>
{render_events(events)}
</div></body></html>"""


def write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path
