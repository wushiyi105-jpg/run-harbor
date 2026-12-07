"""Server-rendered pages for the Run Harbor workbench."""

from __future__ import annotations

import html
import json
from datetime import datetime, timedelta, timezone

from . import domain

CST = timezone(timedelta(hours=8))


def esc(value):
    return html.escape(str(value), quote=True)


def fmt_time(value):
    if not value:
        return "—"
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(CST).strftime("%m-%d %H:%M")
    except ValueError:
        return str(value)


def badge(status):
    return f'<span class="badge badge-{esc(status)}">{esc(domain.status_label(status))}</span>'


def progress_bar(percent, label=""):
    return f'''<div class="progress" role="progressbar" aria-valuenow="{percent}" aria-valuemin="0" aria-valuemax="100" aria-label="{esc(label or '运行进度')}"><span style="width:{percent}%"></span></div><div class="small muted">{percent}%</div>'''


NAV = [
    ("/app", "工作台"),
    ("/app/tasks", "任务"),
    ("/app/tasks/new", "新建任务"),
    ("/app/assistant", "AI 助手"),
    ("/app/me", "我的"),
    ("/app/settings", "设置"),
    ("/help", "帮助"),
]


def layout(title, body, active="", flash=None, error=None):
    nav = "".join(
        f'<a class="{"active" if href == active else ""}" href="{href}">{label}</a>' for href, label in NAV
    )
    flash_html = f'<div class="flash ok" role="status">{esc(flash)}</div>' if flash else ""
    error_html = f'<div class="flash error" role="alert">{esc(error)}</div>' if error else ""
    return f'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(title)} · Run Harbor</title>
<style>
:root{{--ink:#102a43;--muted:#627d98;--paper:#f6f3ec;--card:#fffdf8;--line:#d9d2c3;--navy:#102a43;--teal:#0f766e;--teal2:#115e59;--sand:#e7dcc6;--amber:#b45309;--red:#b42318;--green:#067647;--blue:#1d4ed8}}
*{{box-sizing:border-box}}
body{{margin:0;background:var(--paper);color:var(--ink);font-family:"Noto Sans SC","Segoe UI",system-ui,sans-serif;line-height:1.65}}
a{{color:var(--teal2)}} a:focus-visible,button:focus-visible,input:focus-visible,textarea:focus-visible,select:focus-visible{{outline:3px solid #0f766e;outline-offset:3px}}
.shell{{display:grid;grid-template-columns:230px minmax(0,1fr);min-height:100vh}}
aside{{background:var(--navy);color:#e6eef5;padding:26px 18px;display:flex;flex-direction:column;gap:22px;min-width:0}}
.brand{{font-size:22px;font-weight:800;letter-spacing:.3px;color:#fff}} .brand small{{display:block;font-size:12px;font-weight:400;color:#a8bfd2;margin-top:4px}}
nav{{display:flex;flex-direction:column;gap:4px}} nav a{{display:block;color:#c9d8e6;text-decoration:none;padding:10px 12px;border-radius:9px;font-weight:600}} nav a:hover,nav a.active{{background:#1f3b56;color:#fff}}
.sidefoot{{margin-top:auto;font-size:12px;color:#a8bfd2;line-height:1.7}}
main{{padding:34px clamp(18px,4vw,52px);max-width:1180px;width:100%;min-width:0}}
h1{{font-size:clamp(26px,4vw,40px);line-height:1.2;margin:0 0 8px;letter-spacing:-.5px}} h2{{font-size:22px;margin:0 0 12px}} h3{{font-size:16px;margin:20px 0 8px}}
.lede{{font-size:17px;color:var(--muted);max-width:760px;margin:0 0 22px}}
.grid{{display:grid;gap:16px}} .cols-3{{grid-template-columns:repeat(3,minmax(0,1fr))}} .cols-2{{grid-template-columns:repeat(2,minmax(0,1fr))}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:20px;box-shadow:0 8px 26px #102a4309}}
.stat{{font-size:32px;font-weight:800;line-height:1.1}} .small{{font-size:12px}} .muted{{color:var(--muted)}}
.badge{{display:inline-block;border-radius:999px;padding:3px 10px;font-size:12px;font-weight:700;background:#e6eef5;color:#334e68;white-space:nowrap}}
.badge-running,.badge-queued{{background:#dbeafe;color:#1d4ed8}} .badge-completed{{background:#dcfae6;color:var(--green)}} .badge-failed,.badge-cancelled{{background:#fee4e2;color:var(--red)}} .badge-interrupted,.badge-awaiting_model{{background:#fef0c7;color:var(--amber)}} .badge-pending{{background:#f2f4f7;color:#475467}} .badge-done{{background:#dcfae6;color:var(--green)}}
.btn,button{{display:inline-block;border:0;border-radius:10px;background:var(--teal);color:#fff;padding:10px 14px;font:inherit;font-weight:700;cursor:pointer;text-decoration:none}} .btn:hover,button:hover{{background:var(--teal2)}} .btn.secondary,button.secondary{{background:#475467}} .btn.ghost,button.ghost{{background:transparent;color:var(--teal2);border:1px solid var(--line)}} .btn.danger,button.danger{{background:var(--red)}} .btn.small,button.small{{padding:6px 10px;font-size:12px;border-radius:8px}}
form.inline{{display:inline}} .actions{{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-top:12px}}
label{{display:block;margin:14px 0;font-weight:700}} input,textarea,select{{display:block;width:100%;margin-top:6px;padding:11px 12px;border:1px solid #b8c4d0;border-radius:10px;font:inherit;background:#fff;color:var(--ink)}}
textarea{{min-height:120px;resize:vertical}} .help{{font-weight:400;color:var(--muted);font-size:12px;margin-top:4px}}
table{{width:100%;border-collapse:collapse}} th,td{{text-align:left;padding:11px 8px;border-bottom:1px solid #e7e1d5;vertical-align:top}} th{{font-size:12px;color:var(--muted);text-transform:uppercase;letter-spacing:.05em}} td.num,th.num{{text-align:right;font-variant-numeric:tabular-nums}}
.progress{{height:10px;background:#e7e1d5;border-radius:999px;overflow:hidden;margin:8px 0 2px}} .progress span{{display:block;height:100%;background:linear-gradient(90deg,var(--teal),#2dd4bf);border-radius:999px}}
.steps{{list-style:none;padding:0;margin:0}} .steps li{{display:flex;gap:12px;align-items:flex-start;padding:10px 0;border-bottom:1px dashed #e7e1d5}} .steps li:last-child{{border-bottom:0}} .dot{{width:22px;height:22px;border-radius:50%;background:#e7e1d5;color:#475467;display:grid;place-items:center;font-size:12px;font-weight:800;flex:none}} .dot.done{{background:var(--green);color:#fff}} .dot.failed{{background:var(--red);color:#fff}} .dot.running{{background:var(--blue);color:#fff}}
pre{{white-space:pre-wrap;word-break:break-word;background:#102a43;color:#e6eef5;padding:16px;border-radius:12px;overflow:auto;font-size:13px;line-height:1.6}}
.flash{{border-radius:12px;padding:12px 14px;margin:0 0 18px;font-weight:600}} .flash.ok{{background:#dcfae6;color:#065f46}} .flash.error{{background:#fee4e2;color:#912018}}
.empty{{border:1px dashed #b8c4d0;border-radius:14px;padding:28px;text-align:center;color:var(--muted);background:#fffdf8}}
.meta{{display:flex;gap:12px;flex-wrap:wrap;align-items:center;margin:10px 0}} .eyebrow{{font-size:12px;letter-spacing:.12em;text-transform:uppercase;color:var(--teal2);font-weight:800}}
.hero{{background:linear-gradient(135deg,#102a43,#134e4a);color:#f0fdfa;border-radius:22px;padding:clamp(24px,5vw,48px);margin-bottom:20px}} .hero h1{{color:#fff}} .hero .lede{{color:#c7e7e2}} .hero .btn{{background:#f0fdfa;color:#0f3d3a}}
.pill{{border:1px solid #b8d8d3;background:#ecfdf5;color:#115e59;padding:4px 10px;border-radius:999px;font-size:12px;font-weight:700}}
.timeline{{list-style:none;padding:0;margin:0}} .timeline li{{border-left:3px solid #d9d2c3;padding:2px 0 14px 14px}} .timeline li:last-child{{padding-bottom:0}}
.split{{display:grid;grid-template-columns:minmax(0,1.3fr) minmax(280px,.7fr);gap:16px}}
.notice{{background:#fffbeb;border:1px solid #f5d58a;border-radius:12px;padding:12px 14px;color:#78350f}}
.sr{{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)}}
footer{{margin-top:28px;padding-top:16px;border-top:1px solid var(--line);color:var(--muted);font-size:12px}}
@media (max-width:900px){{.shell{{grid-template-columns:1fr}} aside{{padding:14px 16px;gap:10px}} .brand small{{display:none}} nav{{flex-direction:row;flex-wrap:wrap;overflow:visible;gap:2px}} nav a{{white-space:nowrap;padding:8px 10px}} .sidefoot{{display:none}} main{{padding:22px 16px}} .cols-3,.cols-2,.split{{grid-template-columns:1fr}} table{{font-size:13px}} th,td{{padding:9px 5px}} .hide-mobile{{display:none}}}}
@media (max-width:420px){{h1{{font-size:26px}} .card{{padding:16px}} .btn,button{{min-height:44px}}}}
</style></head><body><div class="shell"><aside><div class="brand">Run Harbor<small>长任务持久运行与恢复</small></div><nav aria-label="主导航">{nav}</nav><div class="sidefoot">v{domain.VERSION}<br>作者：shiyi<br>18384198104</div></aside><main>{flash_html}{error_html}{body}<footer>Run Harbor · 示例数据会明确标注 · <a href="/help">数据与恢复说明</a></footer></main></div></body></html>'''


def landing():
    body = '''
<div class="hero"><div class="eyebrow">Durable run workbench</div><h1>批量任务跑到一半，<br>也能从检查点接着走。</h1>
<p class="lede">Run Harbor 把长任务拆成可观察的步骤，按间隔保存检查点，中断后恢复、失败后重试，并把周报成品留在可下载的产物区。</p>
<div class="actions"><a class="btn" href="/app">打开工作台</a><a class="btn ghost" href="/help" style="border-color:#8fc9c1;color:#d9fbf5">查看恢复边界</a></div></div>
<div class="grid cols-3"><div class="card"><div class="eyebrow">01 队列</div><h3>创建与排队</h3><p class="muted">输入任务与步骤，运行进入队列；一次推进一个步骤，不会把“已调度”说成“已完成”。</p></div>
<div class="card"><div class="eyebrow">02 检查点</div><h3>中断可恢复</h3><p class="muted">检查点保存游标、步骤状态和产物哈希；恢复会从最近检查点继续，之后步骤会重新执行。</p></div>
<div class="card"><div class="eyebrow">03 成品</div><h3>模型发布后交付</h3><p class="muted">数据、摘要草稿和报告草稿分别落盘；正式周报只在模型生成摘要并判断后发布，支持单文件与 ZIP 下载。</p></div></div>'''
    return layout("长任务持久运行", body, active="/")


def _run_row(run, task=None):
    return f'''<tr><td><a href="/app/runs/{esc(run["id"])}">{esc(run["id"])}</a><div class="small muted">{esc(run.get("task_name") or (task["name"] if task else ""))}</div></td>
<td>{badge(run["status"])}</td><td class="num">{run["cursor"]}</td><td class="small muted">{fmt_time(run["created_at"])}</td></tr>'''


def workbench(tasks, runs, artifacts, error=None):
    active = [r for r in runs if r["status"] in domain.ACTIVE_RUN_STATUSES]
    completed = [r for r in runs if r["status"] == "completed"]
    waiting = [r for r in runs if r["status"] == "awaiting_model"]
    stats = f'''<div class="grid cols-3"><div class="card"><div class="muted small">活动运行</div><div class="stat">{len(active)}</div><div class="small muted">排队、运行中、中断或等待模型</div></div>
<div class="card"><div class="muted small">已完成运行</div><div class="stat">{len(completed)}</div><div class="small muted">正式周报已由模型发布</div></div>
<div class="card"><div class="muted small">等待模型</div><div class="stat">{len(waiting)}</div><div class="small muted">本地步骤完成，正式结果未发布</div></div></div>'''
    if runs:
        rows = "".join(_run_row(run) for run in runs[:8])
        queue = f'<table><thead><tr><th>运行</th><th>状态</th><th class="num">游标</th><th>创建</th></tr></thead><tbody>{rows}</tbody></table>'
    else:
        queue = '<div class="empty"><strong>还没有运行。</strong><p>先建一个批量周报任务；默认步骤会产出示例数据、摘要和报告。</p><a class="btn" href="/app/tasks/new">新建第一个任务</a></div>'
    if tasks:
        cards = "".join(
            f'''<a class="card" href="/app/tasks/{esc(t["id"])}" style="text-decoration:none;color:inherit"><div class="meta">{badge(t["status"])}<span class="small muted">{esc(t["id"])}</span></div><h3>{esc(t["name"])}</h3><div class="small muted">{len(t["steps"])} 个步骤 · {t.get("artifact_count",0)} 个产物 · 更新 {fmt_time(t["updated_at"])}</div></a>'''
            for t in tasks[:6]
        )
        recent = f'<div class="grid cols-2">{cards}</div>'
    else:
        recent = '<div class="empty">任务列表为空。新建后会显示最近运行和成品。</div>'
    body = f'''<div class="eyebrow">Workbench</div><h1>运行队列</h1><p class="lede">先看正在跑或需要恢复的运行，再看最近任务。推进、恢复、取消和重试都在运行详情里。</p>{stats}
<div class="split" style="margin-top:18px"><div class="card"><div class="meta"><h2 style="margin:0">队列</h2><span class="pill">一次一步，状态落库</span></div>{queue}</div>
<div class="card"><h2>快速开始</h2><p class="muted">默认周报任务包含：拉取周报数据 → 生成本地摘要草稿 → 导出草稿。正式周报还要配置 BYOK 模型，运行「生成」与「判断」并确认发布。</p><a class="btn" href="/app/tasks/new">新建任务</a><a class="btn ghost" href="/app/assistant">打开 AI 助手</a></div></div>
<h2 style="margin-top:26px">最近任务</h2>{recent}'''
    return layout("运行队列", body, active="/app", error=error)


def tasks_page(tasks, error=None):
    if tasks:
        rows = "".join(
            f'''<tr><td><a href="/app/tasks/{esc(t["id"])}">{esc(t["name"])}</a><div class="small muted">{esc(t["id"])} · 检查点每 {t["checkpoint_every"]} 步</div></td><td>{badge(t["status"])}</td><td class="num">{len(t["steps"])}</td><td class="num">{t.get("artifact_count",0)}</td><td class="small muted">{fmt_time(t["updated_at"])}</td></tr>'''
            for t in tasks
        )
        table = f'<table><thead><tr><th>任务</th><th>状态</th><th class="num">步骤</th><th class="num">产物</th><th>更新</th></tr></thead><tbody>{rows}</tbody></table>'
    else:
        table = '<div class="empty"><strong>暂无任务。</strong><p>新建一个批量周报任务，运行后会在这里看到状态与产物。</p><a class="btn" href="/app/tasks/new">新建任务</a></div>'
    body = f'<div class="eyebrow">Tasks</div><h1>任务</h1><p class="lede">每个任务保留自己的步骤定义；运行是任务的执行记录，可多次创建。</p><div class="actions"><a class="btn" href="/app/tasks/new">新建任务</a></div><div class="card" style="margin-top:16px">{table}</div>'
    return layout("任务", body, active="/app/tasks", error=error)


def new_task(error=None):
    body = '''<div class="eyebrow">New run</div><h1>新建批量周报任务</h1><p class="lede">任务保存后先进入草稿；点“创建运行”后才会排队执行。步骤名称包含“数据 / 摘要 / 导出”时会使用对应业务处理器。正式周报必须由模型生成摘要并判断后发布。</p>
<div class="split"><div class="card"><form method="post" action="/app/tasks"><label>任务名称<input name="name" value="第三季度周报批处理" maxlength="80" required></label>
<label>步骤（每行一个）<textarea name="steps" rows="6" required>拉取周报数据
生成摘要
导出周报</textarea><div class="help">最多 20 步。没有专用处理器的步骤只写执行记录，不伪造业务成品。</div></label>
<label>每几步保存检查点<input type="number" name="checkpoint_every" value="1" min="1" max="20" required></label>
<div class="actions"><button type="submit">保存任务</button><a class="btn ghost" href="/app/tasks">取消</a></div></form></div>
<div class="card"><h2>这条流程会产出什么</h2><ul class="muted"><li>weekly-data.json：带“示例数据”标记的周报统计</li><li>weekly-summary.draft.md：本地规则草稿，不是正式摘要</li><li>weekly-report.draft.md / .json：本地草稿；正式 weekly-report.md / .json 必须走模型生成、模型判断和用户发布确认</li></ul><div class="notice">示例数据不代表真实经营结果；未配置模型时运行会停在“等待模型”。</div></div></div>'''
    return layout("新建任务", body, active="/app/tasks/new", error=error)


def _step_list(steps):
    items = []
    for step in steps:
        dot = f'<span class="dot {esc(step["status"])}">{step["idx"] + 1}</span>'
        detail = f'<div><strong>{esc(step["name"])}</strong><div class="small muted">{esc(domain.status_label(step["status"]))}'
        if step.get("error"):
            detail += f' · <span style="color:var(--red)">{esc(step["error"])}</span>'
        detail += "</div></div>"
        items.append(f"<li>{dot}{detail}</li>")
    return '<ul class="steps">' + "".join(items) + "</ul>"


def task_page(task, runs, artifacts, checkpoints, events, latest_steps=None, publication=None, error=None, flash=None):
    latest = runs[0] if runs else None
    steps = latest_steps or []
    prog = domain.progress(steps) if steps else {"percent": 0, "done": 0, "total": len(task["steps"])}
    if latest:
        run_actions = ""
        if latest["status"] in ("queued", "running"):
            run_actions += f'<form class="inline" method="post" action="/app/runs/{esc(latest["id"])}/advance"><button type="submit">推进下一步</button></form>'
            run_actions += f'<form class="inline" method="post" action="/app/runs/{esc(latest["id"])}/cancel"><button class="ghost" type="submit">取消运行</button></form>'
        elif latest["status"] == "awaiting_model":
            run_actions += f'<a class="btn" href="/app/assistant?task_id={esc(task["id"])}&capability=generate">用模型生成摘要</a><a class="btn ghost" href="/app/settings/ai">模型接入</a>'
        elif latest["status"] == "interrupted":
            run_actions += f'<form class="inline" method="post" action="/app/runs/{esc(latest["id"])}/resume"><button type="submit">从检查点恢复</button></form>'
            run_actions += f'<form class="inline" method="post" action="/app/runs/{esc(latest["id"])}/retry"><button class="secondary" type="submit">重试失败步骤</button></form>'
        elif latest["status"] == "failed":
            run_actions += f'<form class="inline" method="post" action="/app/runs/{esc(latest["id"])}/retry"><button type="submit">重试失败步骤</button></form>'
        latest_card = f'''<div class="card"><div class="meta"><h2 style="margin:0">最近运行 <a href="/app/runs/{esc(latest["id"])}">{esc(latest["id"])}</a></h2>{badge(latest["status"])}</div>
{progress_bar(prog["percent"], "最近运行进度")}<div class="small muted">{prog["done"]}/{prog["total"]} 步 · 游标 {latest["cursor"]} · 第 {latest["attempt"]} 次尝试</div>{_step_list(steps) if steps else '<p class="muted">没有步骤记录。</p>'}<div class="actions">{run_actions}</div></div>'''
    else:
        latest_card = '<div class="empty">还没有运行。<form method="post" action="/app/tasks/' + esc(task["id"]) + '/runs"><button type="submit">创建运行</button></form></div>'
    artifacts_html = "".join(
        f'<tr><td><a href="/app/artifacts/{esc(a["id"])}">{esc(a["name"])}</a><div class="small muted">步骤 {a["step_index"] + 1} · {esc(a["sha256"][:12])}…</div></td><td class="num">{a["bytes"]}</td><td class="small muted">{fmt_time(a["created_at"])}</td></tr>'
        for a in artifacts
    )
    if artifacts:
        artifacts_card = f'<table><thead><tr><th>产物</th><th class="num">字节</th><th>生成</th></tr></thead><tbody>{artifacts_html}</tbody></table><div class="actions"><a class="btn secondary" href="/app/tasks/{esc(task["id"])}/export.zip">下载全部 ZIP</a></div>'
    else:
        artifacts_card = '<div class="empty">还没有产物。完成数据、摘要或报告步骤后会出现在这里。</div>'
    checkpoint_html = "".join(
        f'<li><strong>步骤 {c["cursor"]}</strong><div class="small muted">{fmt_time(c["created_at"])} · sha {esc(c["sha"][:16])}…</div></li>' for c in checkpoints
    ) or '<li class="muted">还没有检查点。</li>'
    events_html = "".join(
        f'<li><strong>{fmt_time(e["created_at"])}</strong> <span class="small muted">{esc(domain.status_label(e["level"]))}</span><div>{esc(e["message"])}</div></li>'
        for e in events[:20]
    ) or '<li class="muted">还没有日志。</li>'
    ai_links = "".join(
        f'<a class="btn ghost small" href="/app/assistant?task_id={esc(task["id"])}&amp;capability={key}">{esc(label)}</a>'
        for key, label in domain.CAPABILITY_LABELS.items()
    )
    if publication:
        gate = publication["manifest"].get("publication_gate") or {}
        publication_card = f'<div class="notice"><strong>正式周报已发布</strong><br>模型 {esc(gate.get("model", ""))} · verdict {esc(gate.get("verdict", ""))} · judge {esc(gate.get("judge_ai_run_id", ""))}<br><span class="small">仅当当前运行的模型摘要与模型判断摘要一致时才会写入。</span></div>'
    elif latest and latest["status"] == "awaiting_model":
        publication_card = '<div class="notice"><strong>正式周报未发布。</strong>本地摘要与报告只是草稿；请配置模型后运行「生成」，再对同一摘要运行「判断」，最后在生成结果页确认发布。</div>'
    else:
        publication_card = '<div class="notice">正式报告必须由模型生成摘要并由模型判断；未配置模型时只保留明确标注的草稿。</div>'
    body = f'''<div class="meta"><a href="/app/tasks">← 返回任务</a><span class="small muted">{esc(task["id"])}</span></div><div class="meta"><h1 style="margin:0">{esc(task["name"])}</h1>{badge(task["status"])}</div>
<p class="lede">{len(task["steps"])} 个步骤 · 检查点每 {task["checkpoint_every"]} 步 · 创建于 {fmt_time(task["created_at"])}</p>
<div class="actions"><form class="inline" method="post" action="/app/tasks/{esc(task["id"])}/runs"><button type="submit">新建运行</button></form><a class="btn secondary" href="/app/assistant?task_id={esc(task["id"])}">AI 助手</a>{ai_links}</div>
<div style="margin-top:16px">{publication_card}</div><div class="split" style="margin-top:18px"><div>{latest_card}<div class="card" style="margin-top:16px"><h2>产物</h2>{artifacts_card}</div></div>
<div><div class="card"><h2>检查点</h2><ul class="timeline">{checkpoint_html}</ul></div><div class="card" style="margin-top:16px"><h2>日志</h2><ul class="timeline">{events_html}</ul></div></div></div>'''
    return layout(task["name"], body, active="/app/tasks", error=error, flash=flash)


def run_page(run, task, steps, checkpoints, artifacts, events, publication=None, error=None, flash=None):
    prog = domain.progress(steps)
    actions = ""
    if run["status"] in ("queued", "running"):
        actions = f'<form class="inline" method="post" action="/app/runs/{esc(run["id"])}/advance"><button type="submit">推进下一步</button></form><form class="inline" method="post" action="/app/runs/{esc(run["id"])}/cancel"><button class="ghost" type="submit">取消</button></form>'
    elif run["status"] == "awaiting_model":
        actions = f'<a class="btn" href="/app/assistant?task_id={esc(task["id"])}&capability=generate">用模型生成摘要</a><a class="btn ghost" href="/app/settings/ai">模型接入</a>'
    elif run["status"] == "interrupted":
        actions = f'<form class="inline" method="post" action="/app/runs/{esc(run["id"])}/resume"><button type="submit">从检查点恢复</button></form><form class="inline" method="post" action="/app/runs/{esc(run["id"])}/retry"><button class="secondary" type="submit">重试</button></form>'
    elif run["status"] == "failed":
        actions = f'<form class="inline" method="post" action="/app/runs/{esc(run["id"])}/retry"><button type="submit">重试失败步骤</button></form>'
    artifacts_html = "".join(
        f'<li><a href="/app/artifacts/{esc(a["id"])}">{esc(a["name"])}</a> <span class="small muted">{a["bytes"]} B · {esc(a["sha256"][:12])}…</span></li>' for a in artifacts
    ) or '<li class="muted">暂无</li>'
    checkpoint_html = "".join(
        f'<li>步骤 {c["cursor"]} · {fmt_time(c["created_at"])} · {esc(c["sha"][:16])}…</li>' for c in checkpoints
    ) or '<li class="muted">暂无</li>'
    events_html = "".join(f'<li>{fmt_time(e["created_at"])} · {esc(e["message"])}</li>' for e in events) or '<li class="muted">暂无</li>'
    if publication:
        gate = publication["manifest"].get("publication_gate") or {}
        publication_note = f'<div class="notice"><strong>正式周报已发布</strong> · {esc(gate.get("model", ""))} · verdict {esc(gate.get("verdict", ""))} · judge {esc(gate.get("judge_ai_run_id", ""))}</div>'
    elif run["status"] == "awaiting_model":
        publication_note = '<div class="notice"><strong>等待模型。</strong>本地草稿已保存，正式周报未发布；请运行模型「生成」和「判断」并确认。</div>'
    else:
        publication_note = ""
    body = f'''<div class="meta"><a href="/app/tasks/{esc(task["id"])}">← {esc(task["name"])}</a><span class="small muted">运行 {esc(run["id"])}</span></div><div class="meta"><h1 style="margin:0">运行详情</h1>{badge(run["status"])}</div>
<p class="lede">游标 {run["cursor"]} / {len(steps)} · 尝试 {run["attempt"]}/{run["max_attempts"]} · 创建 {fmt_time(run["created_at"])}</p>{progress_bar(prog["percent"], "步骤完成度")}
{('<div class="notice">失败原因：' + esc(run["last_error"]) + '</div>') if run.get("last_error") else ""}{publication_note}
<div class="actions">{actions}</div><div class="split" style="margin-top:18px"><div class="card"><h2>步骤</h2>{_step_list(steps)}</div><div><div class="card"><h2>产物</h2><ul>{artifacts_html}</ul></div><div class="card" style="margin-top:16px"><h2>检查点</h2><ul>{checkpoint_html}</ul></div><div class="card" style="margin-top:16px"><h2>日志</h2><ul class="timeline">{events_html}</ul></div></div></div>'''
    return layout("运行详情", body, active="/app", error=error, flash=flash)


def _scope_block(scope):
    fingerprint = str(scope.get("key_fingerprint") or "")
    fingerprint = fingerprint[:12] + "…" if fingerprint else "未记录"
    return f'''<div class="notice"><strong>即将发送到：</strong>{esc(scope.get("destination"))}<br><strong>模型：</strong>{esc(scope.get("model"))}<br><strong>配置代际：</strong>{esc(scope.get("config_version"))}<br><strong>Key 指纹：</strong>{esc(fingerprint)}<br><strong>字段：</strong>{esc("、".join(scope.get("fields", [])))}<br><strong>范围摘要：</strong>{esc(scope.get("digest", ""))}<br><strong>消息摘要：</strong>{esc(scope.get("messages_digest", ""))}</div><details style="margin-top:10px"><summary>展开完整发送内容</summary><pre>{esc(json.dumps(scope.get("messages", []), ensure_ascii=False, indent=2))}</pre></details>'''


def assistant_page(tasks, selected_task, ai_runs, config, pending=None, ai=None, result=None, trace=None, error=None, flash=None, capability="judge"):
    task_options = "".join(
        f'<option value="{esc(t["id"])}" {"selected" if selected_task and t["id"] == selected_task["id"] else ""}>{esc(t["name"])} · {esc(t["id"])}</option>'
        for t in tasks
    ) or '<option value="">先新建任务</option>'
    caps = "".join(
        f'<option value="{key}" {"selected" if key == capability else ""}>{esc(label)}</option>' for key, label in domain.CAPABILITY_LABELS.items()
    )
    result_html = ""
    if result:
        result_html = f'<div class="card"><h2>结果</h2><pre>{esc(json.dumps(result, ensure_ascii=False, indent=2))}</pre></div>'
    if trace:
        result_html += '<div class="card"><h2>工具轨迹</h2><ol class="timeline">' + "".join(
            f'<li><strong>第 {item.get("round")} 轮</strong> · {esc(item.get("action"))} {esc(item.get("tool", ""))}<div class="small muted">{esc(json.dumps(item.get("observation") or item.get("summary") or {}, ensure_ascii=False))}</div></li>'
            for item in trace
        ) + "</ol></div>"
    pending_html = ""
    if pending:
        scope = pending.get("scope") or {}
        scope["digest"] = pending.get("digest")
        pending_html = f'<div class="card"><div class="eyebrow">Send confirmation</div><h2>确认这次外发</h2>{_scope_block(scope)}<div class="actions"><form method="post" action="/app/assistant/confirm/{esc(pending["id"])}"><button type="submit">确认请求模型</button></form><form method="post" action="/app/assistant/cancel/{esc(pending["id"])}"><button class="ghost" type="submit">取消这次外发</button></form><a class="btn ghost" href="/app/assistant?task_id={esc(pending["task_id"])}">返回</a></div></div>'
    if ai and ai.get("status") == "awaiting_next" and ai.get("capability") == "plan":
        pending_html += f'<div class="card"><h2>下一轮规划</h2><p class="muted">模型已经看到上一轮工具结果。继续会生成一份新的发送范围，需要再次确认。</p><form method="post" action="/app/assistant/continue/{esc(ai["id"])}"><button type="submit">准备下一轮</button></form></div>'
    if ai and ai.get("capability") == "generate" and ai.get("status") == "completed":
        pending_html += f'<div class="card"><h2>发布正式周报</h2><p class="muted">正式发布要求：该摘要已由模型生成，且存在绑定同一摘要与运行摘要的模型「判断」，verdict 为 low 或 medium。缺失时发布会拒绝，不会改写草稿。</p><form method="post" action="/app/assistant/apply/{esc(ai["id"])}"><button type="submit">生成并发布正式周报</button></form><a class="btn ghost" href="/app/assistant?task_id={esc(ai["task_id"])}&amp;capability=judge">先运行判断</a></div>'
    history = "".join(
        f'<li><strong>{esc(domain.CAPABILITY_LABELS.get(item["capability"], item["capability"]))}</strong> · {badge(item["status"])} <span class="small muted">{esc(item["mode"])} · {fmt_time(item["created_at"])}</span><div class="small muted">运行 {esc(item.get("run_id") or "—")}</div></li>'
        for item in ai_runs[:8]
    ) or '<li class="muted">还没有 AI 请求。</li>'
    body = f'''<div class="eyebrow">Assistant</div><h1>AI 助手</h1><p class="lede">判断、解释、生成和规划共用当前任务的真实步骤与产物。未配置模型时只生成本地规则草稿，不能发布正式周报。</p>
<div class="split"><div><div class="card"><form method="get" action="/app/assistant"><label>任务<select name="task_id">{task_options}</select></label><label>能力<select name="capability">{caps}</select></label><label>补充要求（可选）<textarea name="instruction" rows="3" placeholder="例如：重点说明阻塞项"> </textarea></label><div class="actions"><button type="submit">选择任务与能力</button></div></form></div>
<div class="card" style="margin-top:16px"><h2>执行</h2><form method="post" action="/app/assistant/prepare"><input type="hidden" name="task_id" value="{esc(selected_task["id"]) if selected_task else ""}"><input type="hidden" name="capability" value="{esc(capability)}"><label>补充要求<textarea name="instruction" rows="3"></textarea></label><div class="actions"><button type="submit">运行能力</button></div></form><div class="small muted">配置模型后会先出现完整发送范围；确认后才发一次。正式周报需要同一运行先完成摘要草稿，再用「生成」产出摘要，随后用「判断」审核同一摘要。</div></div>
{pending_html}{result_html}</div><div><div class="card"><h2>模型状态</h2><p>{esc("已配置；外发前确认" if config["configured"] else "未配置；正式报告不可用，只生成本地草稿")}</p><p class="small muted">配置代际 {esc(config.get("config_version", 0))} · 今日预算 {esc(config.get("used_today", 0))}/{esc(config.get("daily_limit", 0))}</p><a class="btn ghost" href="/app/settings/ai">模型接入设置</a></div><div class="card" style="margin-top:16px"><h2>最近 AI 记录</h2><ul class="timeline">{history}</ul></div></div></div>'''
    return layout("AI 助手", body, active="/app/assistant", error=error, flash=flash)


def me_page(profile, counts):
    body = f'''<div class="eyebrow">Local identity</div><h1>我的</h1><p class="lede">这是本机单人工作区。没有在线登录；显示名和偏好只保存在当前数据目录。</p>
<div class="split"><div class="card"><h2>{esc(profile.get("display_name", "本机用户"))}</h2><p class="muted">本机使用者 · Run Harbor v{domain.VERSION}</p><div class="actions"><a class="btn" href="/app/settings">编辑设置</a><a class="btn ghost" href="/help">数据说明</a></div></div>
<div class="card"><h2>当前工作</h2><div class="grid cols-3"><div><div class="small muted">任务</div><div class="metric">{counts["tasks"]}</div></div><div><div class="small muted">运行</div><div class="metric">{counts["runs"]}</div></div><div><div class="small muted">产物</div><div class="metric">{counts["artifacts"]}</div></div></div><p class="small muted">私有链接只在当前本机服务内可访问；本版本不提供多人权限。</p><a class="btn ghost" href="/app">回到工作台</a></div></div>'''
    return layout("我的", body, active="/app/me")


def settings_page(config, profile, error=None, flash=None, test_result=None):
    test_html = f'<div class="flash ok">{esc(test_result)}</div>' if test_result else ""
    body = f'''<div class="eyebrow">Settings</div><h1>设置</h1><p class="lede">这是本机单人工作区；资料和产物保存在本机 SQLite 与数据目录。</p>
<div class="split"><div class="card"><h2>本机身份</h2><form method="post" action="/app/settings"><label>显示名称<input name="display_name" value="{esc(profile.get("display_name", "本机用户"))}" maxlength="40"></label><div class="actions"><button type="submit">保存</button></div></form><div class="small muted">本版本不提供在线账户与多人权限；私有链接只在当前本机服务内可访问。</div></div>
<div class="card"><h2>模型接入</h2><p>{esc("已配置" if config["configured"] else "未配置，正式报告不可用；只生成本地草稿")}</p><p class="small muted">Key：{esc(config["key_masked"])} · 状态：{esc(config["status"])}</p><a class="btn" href="/app/settings/ai">管理模型接入</a></div></div>{test_html}'''
    return layout("设置", body, active="/app/settings", error=error, flash=flash)


def ai_settings_page(config, error=None, flash=None):
    body = f'''<div class="eyebrow">BYOK</div><h1>模型接入</h1><p class="lede">只支持 OpenAI 兼容的 Chat Completions。Key 服务端加密保存，页面只显示掩码；保存不等于验证。</p>
<div class="split"><div class="card"><form method="post" action="/app/settings/ai"><label>API Base URL<input name="base_url" value="{esc(config["base_url"])}" placeholder="https://api.example.com/v1" required></label><label>模型名<input name="model" value="{esc(config["model"])}" placeholder="your-model" required></label><label>API Key<input type="password" name="api_key" placeholder="{esc(config["key_masked"])}" autocomplete="off"></label><div class="actions"><button type="submit">保存配置</button></div></form>
<div class="actions"><form method="post" action="/app/settings/ai/test"><button class="secondary" type="submit">测试连接</button></form><form method="post" action="/app/settings/ai/clear"><button class="ghost" type="submit">删除 Key</button></form></div></div>
<div class="card"><h2>当前状态</h2><p>{esc("已配置" if config["configured"] else "未配置")}</p><p class="small muted">Key：{esc(config["key_masked"])}<br>状态：{esc(config["status"])}<br>最近验证：{esc(fmt_time(config["verified_at"]))}<br>配置代际：{esc(config.get("config_version", 0))}<br>Key 指纹：{esc((config.get("key_fingerprint") or "未记录")[:12])}<br>今日模型预算：{esc(config.get("used_today", 0))}/{esc(config.get("daily_limit", 0))}</p><div class="notice">测试连接会向填写的地址发送一条固定 JSON 文本；不会发送任务资料或产物。实际外发只在确认页消费一次，且必须与确认时的地址、模型、Key 指纹和配置代际一致。</div></div></div>'''
    return layout("模型接入", body, active="/app/settings", error=error, flash=flash)


def help_page():
    body = '''<div class="eyebrow">Help</div><h1>怎样开始与恢复</h1><div class="split"><div class="card"><h2>开始</h2><ol><li>在“新建任务”填写任务名称和步骤。</li><li>保存后点“创建运行”，运行进入队列。</li><li>在运行详情点“推进下一步”，一步一次；数据、摘要草稿和报告草稿会依次保存。</li><li>本地步骤完成后运行停在“等待模型”。配置模型后，用「生成」产出摘要、用「判断」审核同一摘要，再在生成结果页确认发布。</li><li>正式发布后才能把 weekly-report.md / .json 作为交付成品下载。</li></ol><h2>中断与失败</h2><p>服务重启会把遗留的运行标为“已中断”。点“从检查点恢复”会回到最近检查点；检查点之后的步骤会重新执行。失败运行可重试，最多 3 次。</p><h2>数据说明</h2><p>本版本使用本地生成的示例周报数据，成品中保留“示例数据”标记。真实业务系统接入、多人账户、后台常驻 worker 不在本轮范围。</p></div><div class="card"><h2>核心模型边界</h2><p>正式周报不能由本地规则单独完成：本地摘要和报告只写 `*.draft`，明确标注 `generated_by=local_rules_v1`，且不更新发布门禁。正式发布要求模型生成摘要、模型判断当前摘要与运行摘要一致、用户确认；模型失败、非法输出、旧摘要判断和配置漂移都会拒绝发布。</p><h2>AI 外发边界</h2><p>每次外发前展示目标地址、模型、字段、Key 指纹和完整消息；确认一次只发一次，确认后改配置或删 Key 会使旧确认失效。每日模型尝试预算按 UTC 持久化计数。规划只允许读取任务快照、产物清单和检查点，不允许 shell、SQL 或任意代码。</p><h2>已知限制</h2><ul class="muted"><li>单机单人，无登录与团队权限。</li><li>运行由页面/CLI 主动推进，不是常驻调度器。</li><li>示例数据，不接真实数据源。</li><li>读屏与完整 WCAG 未验证。</li></ul><p><a href="/app">返回工作台</a></p></div></div>'''
    return layout("帮助", body, active="/help")

