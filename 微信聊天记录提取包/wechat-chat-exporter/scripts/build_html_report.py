"""Build a self-contained, searchable offline HTML report from an exported WeChat CSV."""

from __future__ import annotations

import argparse
import csv
from collections import Counter, defaultdict
from datetime import datetime
import html
import json
from pathlib import Path


PALETTE = ["#ff8a5b", "#53c4b7", "#f6c453", "#7d91ff", "#d17bc3", "#8ecf62", "#ef6f8f"]


def safe(value: object) -> str:
    return html.escape(str(value), quote=True)


def load_summary(path: Path | None, group: str, rows: list[dict[str, str]]) -> dict:
    if path and path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    first = rows[0]["时间"] if rows else ""
    last = rows[-1]["时间"] if rows else ""
    return {
        "title": f"{group} · 聊天汇总",
        "overview": f"本报告收录 {len(rows):,} 条本地消息，北京时间覆盖 {first} 至 {last}。所有内容纯本地生成，可直接全文检索或喂给 AI 整理干货与制作网页。",
        "highlights": [
            "所有统计与记录均来自本机微信加密数据库只读解密（含实时 WAL 帧）",
            "支持按日期、发言成员、消息类型与任意关键词秒级检索",
            "图片、语音和视频仅显示类型占位，不包含媒体二进制文件",
        ],
        "decisions": [],
        "risks": ["聊天记录包含群成员发言与昵称，仅供本人学习整理使用，请勿未经脱敏直接公开发布。"],
        "next_actions": [],
        "daily": [],
    }


def render_cards(items: list[str], empty: str) -> str:
    if not items:
        return f'<div class="empty-note">{safe(empty)}</div>'
    return "".join(f'<article class="insight-card"><span class="card-dot"></span><p>{safe(item)}</p></article>' for item in items)


def build_report(csv_path: Path, output_path: Path, group: str, summary_path: Path | None = None) -> None:
    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    if not rows:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            f"<!doctype html><meta charset='utf-8'><title>{safe(group)}</title><body style='font-family:sans-serif;padding:40px'><h1>{safe(group)}</h1><p>所选时间范围内暂无消息记录。</p></body>",
            encoding="utf-8",
        )
        return

    for row in rows:
        row["日期"] = row["时间"][:10]
        row["短时间"] = row["时间"][11:19]

    summary = load_summary(summary_path, group, rows)
    day_counts = Counter(row["日期"] for row in rows)
    sender_counts = Counter(row["发送者"] for row in rows)
    type_counts = Counter(row["消息类型"] for row in rows)
    hourly_counts = Counter(row["时间"][11:13] for row in rows)
    daily_senders: dict[str, Counter] = defaultdict(Counter)
    for row in rows:
        daily_senders[row["日期"]][row["发送者"]] += 1

    max_day = max(day_counts.values())
    day_bars = "".join(
        f'<div class="bar-row"><span>{safe(day[5:])}</span><div class="bar-track"><i style="width:{count / max_day * 100:.1f}%"></i></div><strong>{count}</strong></div>'
        for day, count in sorted(day_counts.items())
    )
    top_senders = sender_counts.most_common(10)
    max_sender = top_senders[0][1]
    sender_bars = "".join(
        f'<div class="bar-row"><span title="{safe(name)}">{safe(name)}</span><div class="bar-track teal"><i style="width:{count / max_sender * 100:.1f}%"></i></div><strong>{count}</strong></div>'
        for name, count in top_senders
    )

    type_total = sum(type_counts.values())
    angle = 0.0
    gradient_parts = []
    legend_parts = []
    for index, (name, count) in enumerate(type_counts.most_common()):
        color = PALETTE[index % len(PALETTE)]
        next_angle = angle + count / type_total * 360
        gradient_parts.append(f"{color} {angle:.1f}deg {next_angle:.1f}deg")
        legend_parts.append(f'<li><i style="background:{color}"></i><span>{safe(name)}</span><strong>{count}</strong></li>')
        angle = next_angle
    donut_style = ",".join(gradient_parts)

    busiest_day, busiest_count = max(day_counts.items(), key=lambda item: item[1])
    busiest_hour, busiest_hour_count = max(hourly_counts.items(), key=lambda item: item[1])
    text_count = type_counts.get("文本", 0) + type_counts.get("引用回复", 0)
    summary_sections = f"""
      <section class="panel summary-panel" id="summary">
        <div class="eyebrow">EXECUTIVE BRIEF</div>
        <h2>{safe(summary.get('title', group + ' · 聊天汇总'))}</h2>
        <p class="lede">{safe(summary.get('overview', ''))}</p>
        <div class="summary-grid">
          <div><h3>核心说明</h3>{render_cards(summary.get('highlights', []), '暂无说明')}</div>
          <div><h3>隐私与提醒</h3>{render_cards(summary.get('risks', []), '暂无提醒')}</div>
        </div>
      </section>
    """

    daily_map = {item.get("date", ""): item for item in summary.get("daily", [])}
    timeline_items = []
    for day, count in sorted(day_counts.items()):
        info = daily_map.get(day, {})
        top = "、".join(name for name, _ in daily_senders[day].most_common(3))
        title = info.get("title") or f"{count} 条消息"
        description = info.get("summary") or f"当天共 {count} 条，主要发言成员：{top}。"
        timeline_items.append(
            f'<article class="timeline-item"><time>{safe(day)}</time><div><h3>{safe(title)}</h3><p>{safe(description)}</p></div><span>{count}</span></article>'
        )

    sender_options = "".join(f'<option value="{safe(name)}">{safe(name)} · {count}</option>' for name, count in sender_counts.most_common())
    type_options = "".join(f'<option value="{safe(name)}">{safe(name)} · {count}</option>' for name, count in type_counts.most_common())
    day_options = "".join(f'<option value="{safe(day)}">{safe(day)} · {count}</option>' for day, count in sorted(day_counts.items()))

    message_data = [
        {"time": row["时间"], "date": row["日期"], "clock": row["短时间"], "sender": row["发送者"], "type": row["消息类型"], "content": row["内容"]}
        for row in rows
    ]
    embedded = json.dumps(message_data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")

    template = r'''<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="dark">
<title>__TITLE__</title>
<style>
:root{--ink:#f5f1e8;--muted:#a8adb9;--bg:#101218;--panel:#181b23;--line:#2a2e39;--orange:#ff8a5b;--teal:#53c4b7;--yellow:#f6c453;--shadow:0 24px 80px rgba(0,0,0,.28)}
*{box-sizing:border-box}html{scroll-behavior:smooth}body{margin:0;background:radial-gradient(circle at 85% 0,#22283a 0,transparent 28%),linear-gradient(135deg,#0e1015,#12151d 50%,#0c0e13);color:var(--ink);font:15px/1.65 "Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}.shell{width:min(1180px,calc(100% - 32px));margin:auto}.hero{padding:64px 0 36px;position:relative}.hero:before{content:"";position:absolute;left:-8px;top:40px;width:78px;height:8px;background:var(--orange);border-radius:99px}.kicker,.eyebrow{color:var(--orange);font-weight:800;letter-spacing:.18em;font-size:12px}.hero h1{font-size:clamp(34px,6vw,64px);line-height:1.08;letter-spacing:-.04em;margin:16px 0 14px;max-width:900px}.hero .sub{max-width:760px;color:var(--muted);font-size:17px}.privacy{margin-top:22px;padding:13px 16px;border:1px solid #684936;background:#2b201b;border-radius:12px;color:#ffd7b8}.metrics{display:grid;grid-template-columns:repeat(4,1fr);gap:14px;margin:18px 0 28px}.metric,.panel{background:linear-gradient(145deg,rgba(28,32,42,.96),rgba(20,22,29,.96));border:1px solid var(--line);box-shadow:var(--shadow);border-radius:20px}.metric{padding:20px}.metric span{color:var(--muted);font-size:12px;text-transform:uppercase;letter-spacing:.12em}.metric strong{display:block;font-size:30px;line-height:1.2;margin-top:8px}.panel{padding:28px;margin:0 0 22px}.panel h2{font-size:26px;margin:8px 0 12px}.lede{font-size:16px;color:#d6d7dc;max-width:950px}.summary-grid{display:grid;grid-template-columns:1fr 1fr;gap:18px;margin-top:20px}.summary-grid h3,.chart-card h3{font-size:14px;color:var(--muted);letter-spacing:.08em}.insight-card{position:relative;display:flex;gap:12px;background:#13161d;border:1px solid #262b36;border-radius:14px;padding:13px 14px;margin:8px 0}.insight-card p{margin:0}.card-dot{flex:0 0 8px;height:8px;background:var(--orange);border-radius:50%;margin-top:8px}.empty-note{color:#777f8f;padding:12px;border:1px dashed #343a48;border-radius:12px}.charts{display:grid;grid-template-columns:1.1fr 1.1fr .8fr;gap:18px}.chart-card{min-width:0}.bar-row{display:grid;grid-template-columns:minmax(72px,120px) 1fr 42px;gap:10px;align-items:center;margin:11px 0}.bar-row span{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;color:#d9d9dc}.bar-row strong{text-align:right}.bar-track{height:8px;background:#262a34;border-radius:99px;overflow:hidden}.bar-track i{display:block;height:100%;background:linear-gradient(90deg,var(--orange),#ffb176);border-radius:inherit}.bar-track.teal i{background:linear-gradient(90deg,var(--teal),#86e0d7)}.donut{width:150px;aspect-ratio:1;border-radius:50%;margin:16px auto;position:relative;background:conic-gradient(__DONUT__)}.donut:after{content:"__TOTAL__";display:grid;place-items:center;position:absolute;inset:27px;background:#171a22;border-radius:50%;font-size:22px;font-weight:800}.legend{list-style:none;padding:0;margin:0}.legend li{display:grid;grid-template-columns:10px 1fr auto;gap:8px;align-items:center;margin:7px 0;color:#c9cbd2}.legend i{width:8px;height:8px;border-radius:50%}.timeline{display:grid;gap:10px}.timeline-item{display:grid;grid-template-columns:112px 1fr 60px;gap:16px;align-items:center;padding:16px;border-left:3px solid var(--teal);background:#13161d;border-radius:4px 14px 14px 4px}.timeline-item time{color:var(--teal);font-weight:700}.timeline-item h3{margin:0 0 3px}.timeline-item p{margin:0;color:var(--muted)}.timeline-item>span{text-align:right;font-size:20px;font-weight:800}.browser-head{display:flex;justify-content:space-between;gap:18px;align-items:end;margin-bottom:18px}.filters{display:grid;grid-template-columns:2fr repeat(3,1fr);gap:10px;margin-bottom:16px}.filters input,.filters select{width:100%;color:var(--ink);background:#10131a;border:1px solid #303643;border-radius:10px;padding:11px 12px;outline:none}.filters input:focus,.filters select:focus{border-color:var(--teal);box-shadow:0 0 0 3px rgba(83,196,183,.12)}.table-wrap{overflow:auto;border:1px solid var(--line);border-radius:14px}table{width:100%;border-collapse:collapse;min-width:780px}th{position:sticky;top:0;background:#20242e;text-align:left;color:#b7bbc5;font-size:12px;letter-spacing:.08em}th,td{padding:12px;border-bottom:1px solid #262a34;vertical-align:top}td:nth-child(1){white-space:nowrap;color:var(--teal)}td:nth-child(2){max-width:190px}td:nth-child(3){white-space:nowrap;color:var(--yellow)}td:nth-child(4){white-space:pre-wrap;word-break:break-word}.pager{display:flex;align-items:center;justify-content:space-between;margin-top:14px;color:var(--muted)}button{border:1px solid #384050;background:#202530;color:var(--ink);padding:9px 14px;border-radius:10px;cursor:pointer}button:hover:not(:disabled){border-color:var(--teal)}button:disabled{opacity:.35;cursor:not-allowed}.footer{padding:22px 0 60px;color:#777f8f;text-align:center}.tag{display:inline-block;padding:4px 9px;background:#26333a;border:1px solid #35535b;border-radius:99px;color:#9fe4dc;font-size:12px}
@media(max-width:900px){.metrics{grid-template-columns:1fr 1fr}.charts,.summary-grid{grid-template-columns:1fr}.filters{grid-template-columns:1fr 1fr}.hero{padding-top:48px}.panel{padding:20px}}@media(max-width:560px){.shell{width:min(100% - 20px,1180px)}.metrics{grid-template-columns:1fr}.filters{grid-template-columns:1fr}.timeline-item{grid-template-columns:1fr}.timeline-item>span{text-align:left}.browser-head{display:block}.hero h1{font-size:36px}}
</style>
</head>
<body>
<main class="shell">
  <header class="hero">
    <div class="kicker">LOCAL WECHAT INTELLIGENCE</div>
    <h1>__GROUP__</h1>
    <p class="sub">从聊天记录中快速提炼干货、金句与共识。纯本地离线 HTML，可随时全文搜索。</p>
    <div class="privacy">隐私提醒：本页包含群聊原文与成员名称，仅供本人学习整理使用，请勿未经脱敏直接上传或公开传播。</div>
  </header>
  <section class="metrics">
    <div class="metric"><span>消息总数</span><strong>__TOTAL_FORMAT__</strong></div>
    <div class="metric"><span>文本与回复</span><strong>__TEXT_COUNT__</strong></div>
    <div class="metric"><span>最活跃日期</span><strong>__BUSY_DAY__</strong><small>__BUSY_DAY_COUNT__ 条</small></div>
    <div class="metric"><span>高峰小时</span><strong>__BUSY_HOUR__:00</strong><small>__BUSY_HOUR_COUNT__ 条</small></div>
  </section>
  __SUMMARY__
  <section class="panel">
    <div class="eyebrow">ACTIVITY MAP</div><h2>聊天节奏</h2>
    <div class="charts">
      <div class="chart-card"><h3>每日消息量</h3>__DAY_BARS__</div>
      <div class="chart-card"><h3>活跃成员 TOP 10</h3>__SENDER_BARS__</div>
      <div class="chart-card"><h3>消息类型</h3><div class="donut"></div><ul class="legend">__LEGEND__</ul></div>
    </div>
  </section>
  <section class="panel"><div class="eyebrow">DAILY TIMELINE</div><h2>每日脉络</h2><div class="timeline">__TIMELINE__</div></section>
  <section class="panel" id="messages">
    <div class="browser-head"><div><div class="eyebrow">MESSAGE EXPLORER</div><h2>完整消息检索</h2></div><span class="tag" id="matchCount"></span></div>
    <div class="filters">
      <input id="search" type="search" placeholder="搜索发送者或消息内容（例如：树林、作品、复盘）…" aria-label="搜索消息">
      <select id="day"><option value="">全部日期</option>__DAY_OPTIONS__</select>
      <select id="sender"><option value="">全部成员</option>__SENDER_OPTIONS__</select>
      <select id="type"><option value="">全部类型</option>__TYPE_OPTIONS__</select>
    </div>
    <div class="table-wrap"><table><thead><tr><th>时间 (北京时间)</th><th>发送者</th><th>类型</th><th>内容</th></tr></thead><tbody id="tbody"></tbody></table></div>
    <div class="pager"><button id="prev">上一页</button><span id="pageInfo"></span><button id="next">下一页</button></div>
  </section>
  <footer class="footer">本地离线生成 · __GENERATED__ · 零外部上传</footer>
</main>
<script>
const DATA=__DATA__;let filtered=DATA,page=1;const pageSize=60;
const $=id=>document.getElementById(id);const esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
function apply(){const q=$("search").value.trim().toLowerCase(),d=$("day").value,s=$("sender").value,t=$("type").value;filtered=DATA.filter(x=>(!d||x.date===d)&&(!s||x.sender===s)&&(!t||x.type===t)&&(!q||(x.sender+" "+x.content).toLowerCase().includes(q)));page=1;render()}
function render(){const pages=Math.max(1,Math.ceil(filtered.length/pageSize));page=Math.min(page,pages);const start=(page-1)*pageSize;$("tbody").innerHTML=filtered.slice(start,start+pageSize).map(x=>`<tr><td>${esc(x.date)}<br><strong>${esc(x.clock)}</strong></td><td>${esc(x.sender)}</td><td>${esc(x.type)}</td><td>${esc(x.content)}</td></tr>`).join("")||'<tr><td colspan="4">没有匹配结果</td></tr>';$("matchCount").textContent=`匹配 ${filtered.length.toLocaleString()} 条`;$("pageInfo").textContent=`第 ${page} / ${pages} 页`;$("prev").disabled=page<=1;$("next").disabled=page>=pages}
["search","day","sender","type"].forEach(id=>$(id).addEventListener(id==="search"?"input":"change",apply));$("prev").onclick=()=>{page--;render();scrollTo({top:$("messages").offsetTop-10,behavior:"smooth"})};$("next").onclick=()=>{page++;render();scrollTo({top:$("messages").offsetTop-10,behavior:"smooth"})};render();
</script>
</body></html>'''

    replacements = {
        "__TITLE__": safe(summary.get("title", group + " · 聊天汇总")),
        "__GROUP__": safe(group),
        "__TOTAL__": str(len(rows)),
        "__TOTAL_FORMAT__": f"{len(rows):,}",
        "__TEXT_COUNT__": f"{text_count:,}",
        "__BUSY_DAY__": safe(busiest_day[5:]),
        "__BUSY_DAY_COUNT__": str(busiest_count),
        "__BUSY_HOUR__": safe(busiest_hour),
        "__BUSY_HOUR_COUNT__": str(busiest_hour_count),
        "__SUMMARY__": summary_sections,
        "__DAY_BARS__": day_bars,
        "__SENDER_BARS__": sender_bars,
        "__DONUT__": donut_style,
        "__LEGEND__": "".join(legend_parts),
        "__TIMELINE__": "".join(timeline_items),
        "__DAY_OPTIONS__": day_options,
        "__SENDER_OPTIONS__": sender_options,
        "__TYPE_OPTIONS__": type_options,
        "__DATA__": embedded,
        "__GENERATED__": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    for token, value in replacements.items():
        template = template.replace(token, value)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(template, encoding="utf-8", newline="\n")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--csv", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--group", required=True)
    parser.add_argument("--summary-json", type=Path)
    args = parser.parse_args()
    build_report(args.csv, args.output, args.group, args.summary_json)
    print(f"HTML={args.output.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
