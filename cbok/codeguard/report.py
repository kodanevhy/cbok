"""Standalone review inbox. All review content is untrusted text."""
from datetime import datetime
import html
import re
import urllib.parse


LABEL = {"direct": "直接改动", "related": "同一函数", "link": "符号链接"}
ORDER = {"direct": 0, "related": 1, "link": 2}
VERDICTS = {"review": "需要你看", "uncertain": "待确认", "clear": "未发现问题"}
FEEDBACK = {"confirmed": "已确认问题", "false-positive": "误报", "fixed": "已修复"}


def _time(value):
    if not value:
        return ""
    try:
        return datetime.fromisoformat(value).astimezone().strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return html.escape(value)


def _link(url, text):
    try:
        parts = urllib.parse.urlsplit(url)
        if (parts.scheme in ("http", "https") and parts.hostname and not parts.username
                and not re.search(r"[\x00-\x20\\]", url)):
            return f'<a href="{html.escape(url)}" target="_blank" rel="noopener noreferrer">{html.escape(text)}</a>'
    except ValueError:
        pass
    return html.escape(text)


def _issues(jira, text):
    keys = dict.fromkeys(re.findall(r"\b[A-Z][A-Z0-9_]+-[0-9]+\b", text))
    return " ".join(_link(f"{jira.rstrip('/')}/browse/{key}", key) if jira else key for key in keys)


def _summaries(jira, issues):
    if not issues:
        return ""
    rows = "".join(f"<li>{_issues(jira, key)} {html.escape(title)}</li>" for key, title in issues.items())
    return f'<details class="muted"><summary>关联工单 · {len(issues)}</summary><ul>{rows}</ul></details>'


def _verdict(item):
    verdict = (item.get("ai") or {}).get("verdict")
    return verdict if verdict in VERDICTS and not item.get("ai_error") else "uncertain"


def _feedback(item):
    review_id = item.get("review_id")
    if type(review_id) is not int or review_id <= 0 or item.get("ai_error"):
        return ""
    if (item.get("ai") or {}).get("verdict") not in VERDICTS:
        return ""
    status = FEEDBACK.get(item.get("feedback"))
    summary = f"评审 #{review_id}" + (f" · {status}" if status else "")
    commands = "".join(f"<li>{label}　<code>cbok codeguard feedback {review_id} {key}</code></li>"
                       for key, label in FEEDBACK.items())
    return f'<details class="muted"><summary>{summary} · 反馈命令</summary><ul>{commands}</ul></details>'


def _reason(item, group):
    if group not in VERDICTS:
        return ""
    ai = item.get("ai") or {}
    reason = item.get("ai_error") or ai.get("reason") or "尚无明确的 AI 结论"
    location = evidence = ""
    if group == "review":
        index = ai.get("hit")
        if type(index) is int and 1 <= index <= len(item["hits"]):
            hit = item["hits"][index - 1]
            location = f'<h4>关联旧行 · <code>{html.escape(hit["path"])}:{int(hit["line"])}</code></h4>'
        if ai.get("evidence"):
            evidence = f'<pre>{html.escape(ai["evidence"])}</pre>'
    return f"""<section class="reason {group}"><h3>{VERDICTS[group]}</h3>
    <p>{html.escape(reason)}</p>{location}{evidence}</section>"""


def _analysis(item, group):
    ai = item.get("ai")
    if group in VERDICTS and (item.get("ai_error") or not {"history", "impact", "checks"}.issubset(ai or {})):
        return ""
    if not ai:
        note = "仅展示 Git 记录" if not item.get("ai_error") else "AI 分析未完成 · " + item["ai_error"]
        return f'<p class="muted">{html.escape(note)}</p>'
    checks = "".join(f"<li>{html.escape(check)}</li>" for check in ai["checks"])
    return f"""<section class="analysis">
    <h3>AI 评审建议 <small>推断，待验证</small></h3>
    <dl><dt>原来的逻辑</dt><dd>{html.escape(ai['history'])}</dd>
    <dt>本次影响</dt><dd>{html.escape(ai['impact'])}</dd>
    <dt>建议验证</dt><dd><ol>{checks}</ol></dd></dl></section>"""


def _diff(text):
    colors = {"+": "add", "-": "del", "@": "hunk"}
    return "".join(f'<span class="{colors.get(line[:1], "")}">{html.escape(line)}</span>'
                   for line in text.splitlines())


def _hit(hit, root, jira):
    path = html.escape(hit["path"]) + ":" + str(int(hit["line"]))
    if hit.get("new_path") and hit["path"] != hit["new_path"]:
        path += " → " + html.escape(hit["new_path"])
    function = f' · {html.escape(hit["function"])}' if hit.get("function") else ""
    commit = hit["commit"]
    url = f"{root}/-/commit/{commit}" if root and re.fullmatch(r"[a-f0-9]{40,64}", commit) else ""
    tickets = _issues(jira, hit["subject"] + "\n" + hit["message"])
    context = hit.get("context") or hit["code"]
    relocated = ""
    if hit.get("relocated_diff"):
        relocated = ('<h4>本次 MR 在同一文件中新增的相似代码</h4>'
                     f'<pre class="diff">{_diff(hit["relocated_diff"])}</pre>')
    return f"""<div class="hit">
    <div class="trail">{_link(url, commit[:8])} {tickets} {html.escape(hit['subject'])}</div>
    <details><summary><b>{LABEL[hit['kind']]} · {int(hit['count'])} 行</b> <code>{path}{function}</code>
    <span class="action">查看差异</span></summary>
    <h4>改动前 · 你的历史代码所在位置</h4><pre>{html.escape(context)}</pre>
    <h4>本次改动</h4><pre class="diff">{_diff(hit['diff'])}</pre>
    {relocated}</details></div>"""


def _evidence(hits, root, jira):
    visible = max(1, sum(hit["kind"] == "direct" for hit in hits))
    rows = [_hit(hit, root, jira) for hit in hits]
    evidence = "".join(rows[:visible])
    if len(rows) > visible:
        evidence += (f'<details class="more"><summary>另有 {len(rows) - visible} 处关联</summary>'
                     f'{"".join(rows[visible:])}</details>')
    return evidence


def _card(item, jira, group):
    hits = sorted(item["hits"], key=lambda hit: ORDER[hit["kind"]])
    kind = hits[0]["kind"]
    url = item.get("web_url") or ""
    root = re.match(r"(.+?)(?:/-)?/merge_requests/\d+/?(?:[?#].*)?$", url)
    evidence = _evidence(hits, root[1] if root else "", jira)
    tickets = _issues(jira, item["title"] + "\n" + (item.get("description") or ""))
    new = '<b class="new">新增</b>' if item.get("is_new") else ""
    return f"""<article data-group="{group}">
    <div class="row"><b class="badge {kind}">{LABEL[kind]}</b>
    <code>{html.escape(item['project'])} !{int(item['iid'])}</code>{new}
    <span class="action">{_link(url, '打开 MR ↗')}</span></div>
    <h2>{html.escape(item['title'])}</h2>
    <div class="row muted"><span>@{html.escape(item['author'])}</span>
    <code>→ {html.escape(item['target_branch'])}</code>{tickets}
    <time>{_time(item.get('updated_at'))}</time></div>
    {_reason(item, group)}{_summaries(jira, item.get('issues'))}
    {_analysis(item, group)}{_feedback(item)}{evidence}</article>"""


def render(data: dict) -> str:
    ai_mode = data.get("ai_mode")
    labels = {**VERDICTS, "all": "全部"} if ai_mode else {"all": "全部", "direct": "直接改动", "related": "其他关联"}
    default = "review" if ai_mode else "all"
    buckets = {key: [] for key in labels}
    for item in sorted(data["items"], key=lambda item: min(ORDER[h["kind"]] for h in item["hits"])):
        if ai_mode:
            group = _verdict(item)
        else:
            group = "direct" if any(h["kind"] == "direct" for h in item["hits"]) else "related"
        buckets[group].append(_card(item, data.get("jira_url"), group))
    counts = {key: len(rows) for key, rows in buckets.items()}
    counts["all"] = len(data["items"])
    filters = "".join(
        f'<input type="radio" name="view" id="{key}" {"checked" if key == default else "disabled" if not counts[key] else ""}>'
        f'<label for="{key}">{label} <b>{counts[key]}</b></label>' for key, label in labels.items())
    warning = ""
    if data["warnings"]:
        errors = "".join(f"<li>{html.escape(msg)}</li>" for msg in data["warnings"])
        warning = f'<aside><strong>扫描不完整 · 请检查以下问题</strong><ul>{errors}</ul></aside>'
    cards = "".join(card for rows in buckets.values() for card in rows)
    if ai_mode and not counts["review"]:
        empty = "扫描未完成，暂时无法确认结果" if warning and not cards else "暂未发现需要你看的具体问题"
        cards = (f'<div class="empty quiet">{empty}'
                 f'<p>{counts["uncertain"]} 个 MR 待确认。此结论仅限本次已分析的改动。</p></div>') + cards
    elif not cards:
        empty = "扫描未完成，暂时无法确认结果" if warning else "本次扫描没有命中你的代码"
        cards = f'<div class="empty">{empty}</div>'
    mode = "历史回放" if data["mode"] == "replay" else "未合并 MR"
    analyzed, reused = data.get("ai_analyzed"), data.get("ai_reused")
    usage = ""
    if type(analyzed) is int and type(reused) is int:
        usage = f"<span>AI 本轮新分析 {analyzed} 个，复用 {reused} 个</span>"
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'">
<title>CodeGuard · 评审收件箱</title><style>{_STYLE}</style></head>
<body><header><div class="row">
<svg aria-hidden="true" width="30" height="30" viewBox="0 0 30 30" fill="none">
<rect width="30" height="30" rx="8" fill="#12695c"/>
<path d="M10 9v12m0-5c6 0 10-1 10-7" stroke="white" stroke-width="2"/>
<circle cx="10" cy="9" r="2.6" fill="white"/><circle cx="10" cy="21" r="2.6" fill="white"/>
<circle cx="20" cy="9" r="2.6" fill="#a7f1c8"/></svg>
<strong>CodeGuard</strong><span class="mode">{mode}</span>
<span class="action">@{html.escape(data["user"])}</span>
<time>{_time(data["generated_at"])}</time></div></header>
<main><h1>评审收件箱</h1>
<div class="row muted"><span>扫描 {int(data["total"])} 个 MR，跳过本人 {int(data["skipped"])} 个</span>
{usage}<code>{html.escape(" · ".join(data["projects"]))}</code></div>
{warning}<section class="inbox" aria-label="筛选评审">{filters}{cards}</section>
</main></body></html>"""


_STYLE = """
:root{--ink:#172c39;--sub:#586b77;--line:#dde4e7;--accent:#096655}
*{box-sizing:border-box}
body{margin:0;background:#f5f7f8;color:var(--ink);font:15px/1.65 system-ui,sans-serif;overflow-wrap:anywhere}
main,header>div{width:min(100% - 40px,984px);margin:auto}
header{background:white;border-bottom:1px solid var(--line)}
header>div{padding:16px 0}
header strong{font-size:18px;letter-spacing:-.6px}
.row{display:flex;align-items:center;gap:6px 14px;flex-wrap:wrap}
.row>*,summary code{min-width:0}
.mode{border-left:1px solid var(--line);padding-left:15px}
time,.muted,.mode,.action,.trail,dt,h4{color:var(--sub);font-size:13px}
.action,time{margin-left:auto}
header time{margin:0}
h1{font-size:28px;letter-spacing:-.7px;margin:32px 0 6px}
h2{font-size:19px;line-height:1.45;margin:14px 0 6px}
h3,h4,p,dl,dd,ol{margin:0}
h3{font-size:14px;margin-bottom:8px;color:var(--accent)}
h4{margin:10px 0 6px}
small{color:var(--sub);font-size:12px;margin-left:6px;font-weight:400}
code,pre,.trail a:first-child{font:13px/1.65 ui-monospace,Menlo,Consolas,monospace}
a{color:var(--accent);text-decoration:none;font-weight:600}
a:hover{text-decoration:underline}
.inbox{margin:24px 0 64px}
input{position:absolute;width:1px;height:1px;opacity:0}
label{display:inline-block;cursor:pointer;font-weight:600;color:var(--sub);padding:6px 6px 10px;margin-right:20px}
label b{font-size:12px;padding:2px 7px;background:#e6eaed;border-radius:20px}
input:checked+label{color:var(--accent);border-bottom:3px solid}
input:checked+label b,.direct{background:#dbf4e9;color:var(--accent)}
input:focus-visible+label{outline:2px solid var(--accent)}
input:disabled+label{opacity:.58;cursor:default}
#direct:checked~[data-group=related],#related:checked~[data-group=direct],
#review:checked~article:not([data-group=review]),#uncertain:checked~article:not([data-group=uncertain]),
#clear:checked~article:not([data-group=clear]),#review:not(:checked)~.quiet{display:none}
article,.empty,aside{background:white;border:1px solid var(--line);border-radius:14px;margin-top:16px;padding:22px 26px;box-shadow:0 2px 5px #15263606}
aside{background:#fff8e8;color:#854800;border-color:#f3dfb9}
ul{margin-bottom:0}
.empty{padding:60px 24px;text-align:center;color:var(--sub)}
.quiet{color:var(--ink);font-size:17px;font-weight:600}
.quiet p{margin-top:6px;font-size:14px;font-weight:400;color:var(--sub)}
.badge,.new,summary b{font-size:12px}
.badge{padding:2px 9px;border-radius:6px}
.related{background:#eaf0fd;color:#3c5888}
.link{background:#ecf0f2;color:#586572}
.new{color:var(--accent)}
.analysis,p.muted{margin-top:16px}
.analysis{padding:16px 18px;background:#f2f8f7;border-radius:9px}
.reason{margin-top:16px;font-size:14px}
.reason h3{margin-bottom:3px}
.reason.review{background:#fff6eb;border-left:3px solid #d47525;padding:14px 16px;border-radius:5px}
.review h3{color:#9a4600}
.review p{font-weight:550;font-size:15px}
.review pre{background:white;margin-top:6px}
.uncertain h3{color:#6c582f}
dl{display:grid;grid-template-columns:76px minmax(0,1fr);gap:9px;font-size:14px}
dt{font-weight:600;line-height:1.8}
dd{white-space:pre-wrap}
ol{padding-left:1.4em}
.hit{border-top:1px solid var(--line);margin-top:16px;padding-top:14px}
.more{margin-top:16px}
.more>summary{padding:9px 12px;border-radius:6px;background:#f4f6f8;color:var(--sub);font-size:13px}
.trail a{margin-right:5px}
summary{display:flex;align-items:baseline;gap:10px;cursor:pointer;padding-top:6px}
summary code{overflow-wrap:anywhere}
summary::-webkit-details-marker{display:none}
summary:before{content:'▸';color:var(--accent)}
details[open]>summary:before{content:'▾'}
summary b,.action{flex-shrink:0}
summary:hover,.action{color:var(--accent)}
pre{margin:0;max-width:100%;overflow:auto;background:#f6f8fa;padding:12px;border-radius:8px;max-height:420px;tab-size:4}
pre.diff{padding:8px 0}
.diff span{display:block;padding:0 12px;width:max-content;min-width:100%;min-height:1.65em}
.add{background:#ddf7e6;color:#185735}
.del{background:#ffe8e8;color:#8c2735}
.hunk{background:#e6efff;color:#304d7d}
@media(max-width:640px){
main,header>div{width:calc(100% - 24px)}
.row{gap:6px 9px}
header time{width:100%}
article,aside{padding:16px}
h1{font-size:24px;margin-top:20px}
h2{font-size:17px}
label{font-size:13px;margin-right:4px;padding-inline:3px}
.analysis{padding:12px}
dl{display:block}
dt{margin-top:8px}
summary{gap:6px;flex-wrap:wrap}
summary code{order:3;width:100%}
pre,.diff span{white-space:pre-wrap;overflow-wrap:anywhere;width:100%;font-size:12px}
}
"""
