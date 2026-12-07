"""Run Harbor business rules.

The domain layer is deliberately free of HTTP, SQLite and model SDK imports.
It validates a weekly-report run, computes progress and produces deterministic
fallbacks that remain usable when no external model is configured.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

VERSION = "0.3.1"
TITLE = "Run Harbor"
TAGLINE = "长任务带检查点运行；模型生成并判断后才能发布正式周报。"
KIND = "durable_run"

TASK_STATUSES = (
    "draft",
    "queued",
    "running",
    "interrupted",
    "awaiting_model",
    "failed",
    "completed",
    "cancelled",
)
ACTIVE_RUN_STATUSES = ("queued", "running", "interrupted", "awaiting_model")
FINAL_RUN_STATUSES = ("completed", "failed", "cancelled")
MAX_STEPS = 20
MAX_ATTEMPTS = 3
CHECKPOINT_LIMIT = 50
MAX_AI_ATTEMPTS_PER_DAY = 20

STATUS_LABELS = {
    "draft": "草稿",
    "queued": "排队中",
    "running": "运行中",
    "interrupted": "已中断",
    "awaiting_model": "等待模型",
    "failed": "失败",
    "completed": "已完成",
    "cancelled": "已取消",
    "pending": "待执行",
    "done": "已完成",
}

CAPABILITIES = ("judge", "explain", "generate", "plan")
CAPABILITY_LABELS = {
    "judge": "判断任务风险",
    "explain": "解释当前进度",
    "generate": "生成周报摘要",
    "plan": "规划下一步工具",
}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def status_label(status: str) -> str:
    return STATUS_LABELS.get(status, status)


def parse_steps(raw) -> list[str]:
    items = [line.strip() for line in str(raw or "").splitlines() if line.strip()]
    if not items:
        raise ValueError("至少需要一个步骤")
    if len(items) > MAX_STEPS:
        raise ValueError(f"步骤不能超过 {MAX_STEPS} 个")
    for item in items:
        if len(item) > 120:
            raise ValueError("单个步骤名称不能超过 120 个字符")
    return items


def validate_task(payload: dict) -> dict:
    name = str(payload.get("name") or payload.get("task") or "").strip()
    if not name:
        raise ValueError("任务名称不能为空")
    if len(name) > 80:
        raise ValueError("任务名称不能超过 80 个字符")
    steps = parse_steps(payload.get("steps", ""))
    try:
        every = int(payload.get("checkpoint_every") or 1)
    except (TypeError, ValueError):
        raise ValueError("检查点间隔必须是整数") from None
    if every < 1 or every > MAX_STEPS:
        raise ValueError(f"检查点间隔必须在 1–{MAX_STEPS} 之间")
    return {"name": name, "steps": steps, "checkpoint_every": every}


def next_step(steps: list[dict]) -> dict | None:
    for step in steps:
        if step["status"] in ("pending", "running"):
            return step
    return None


def progress(steps: list[dict]) -> dict:
    total = len(steps)
    done = sum(1 for step in steps if step["status"] == "done")
    pct = round(done * 100 / total) if total else 0
    return {"total": total, "done": done, "percent": pct}


def derive_task_status(run_status: str) -> str:
    return run_status if run_status in TASK_STATUSES else "draft"


def digest(value) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def core_digest(task: dict, run: dict, data_sha256: str, draft_summary_sha256: str, model_summary_sha256: str = "") -> str:
    """Business-state fingerprint used to bind model generation and judgment.

    It deliberately covers the task definition, the run identity/attempt and the
    data/draft-summary hashes.  UI timestamps and mutable status strings are
    excluded so the same business state keeps the same digest.
    """
    return digest(
        {
            "product": "run-harbor",
            "task_id": task["id"],
            "task_name": task["name"],
            "steps": list(task["steps"]),
            "checkpoint_every": int(task["checkpoint_every"]),
            "run_id": run["id"],
            "attempt": int(run["attempt"]),
            "data_sha256": data_sha256,
            "draft_summary_sha256": draft_summary_sha256,
            "model_summary_sha256": model_summary_sha256,
        }
    )


def step_handler(name: str) -> str:
    text = name.lower()
    if any(key in text for key in ("拉取", "数据", "data", "fetch")):
        return "data"
    if any(key in text for key in ("摘要", "总结", "summary", "generate")):
        return "summary"
    if any(key in text for key in ("导出", "报告", "report", "export")):
        return "report"
    return "generic"


def sample_weekly_data(task_name: str) -> dict:
    """Deterministic, clearly labelled sample data for the report slice."""
    weeks = [
        {"week": "第 1 周", "reports": 42, "blocked": 2, "hours": 18.5},
        {"week": "第 2 周", "reports": 48, "blocked": 1, "hours": 17.0},
        {"week": "第 3 周", "reports": 51, "blocked": 3, "hours": 19.5},
    ]
    return {
        "task": task_name,
        "source": "local_sample_v1",
        "sample": True,
        "note": "示例数据由本地规则生成，用于演示批量周报流程，不代表真实业务指标。",
        "weeks": weeks,
        "totals": {
            "reports": sum(item["reports"] for item in weeks),
            "blocked": sum(item["blocked"] for item in weeks),
            "hours": round(sum(item["hours"] for item in weeks), 1),
        },
    }


def local_summary(task_name: str, data: dict) -> dict:
    totals = data["totals"]
    weeks = data["weeks"]
    trend = weeks[-1]["reports"] - weeks[0]["reports"]
    lines = [
        f"# {task_name} · 周报摘要",
        "",
        "> 本文由本地规则根据示例数据生成，可在 AI 助手中改写后再导出。",
        "",
        f"- 覆盖周期：{weeks[0]['week']} 至 {weeks[-1]['week']}",
        f"- 周报总数：{totals['reports']} 份",
        f"- 阻塞项：{totals['blocked']} 项",
        f"- 累计工时：{totals['hours']} 小时",
        f"- 首尾周变化：{trend:+d} 份",
        "",
        "## 观察",
        "",
        f"第 3 周产出为 {weeks[-1]['reports']} 份，较首周{'增加' if trend >= 0 else '减少'} {abs(trend)} 份。",
        f"阻塞项共 {totals['blocked']} 项，建议在下次批处理前逐项确认来源与负责人。",
        "",
        "## 下周动作",
        "",
        "1. 复核阻塞项并补上负责人。",
        "2. 将模板变更记录到版本说明，避免批量导出时混用旧模板。",
        "3. 保持检查点间隔为可回滚的粒度，失败后先恢复再重试。",
        "",
    ]
    return {"markdown": "\n".join(lines), "trend": trend, "generated_by": "local_rules_v1"}


def build_report(task_name: str, data: dict, summary: str, gate: dict | None = None, draft: bool = False) -> tuple[str, dict]:
    totals = data["totals"]
    status_lines = (
        [
            "",
            "> **草稿状态**：本文件由本地规则生成，只用于检查流程；正式周报必须由模型生成摘要、模型判断并按当前运行绑定发布。",
            "",
        ]
        if draft or not gate
        else [
            "",
            f"> **模型发布**：{gate.get('model', '')} · verdict={gate.get('verdict', '')} · judge={gate.get('judge_ai_run_id', '')}",
            "",
        ]
    )
    report = "\n".join(
        [
            f"# {task_name} · 批量周报成品",
            "",
            "## 交付说明",
            "",
            "本成品由 Run Harbor 的持久运行生成。数据来源标记为示例数据，导出时保留该标记。",
            *status_lines,
            "## 关键数字",
            "",
            "| 指标 | 数值 |",
            "| --- | ---: |",
            f"| 周报总数 | {totals['reports']} |",
            f"| 阻塞项 | {totals['blocked']} |",
            f"| 累计工时 | {totals['hours']} |",
            "",
            "## 摘要",
            "",
            summary.strip(),
            "",
            "## 数据表",
            "",
            "| 周期 | 周报数 | 阻塞项 | 工时 |",
            "| --- | ---: | ---: | ---: |",
        ]
        + [f"| {w['week']} | {w['reports']} | {w['blocked']} | {w['hours']} |" for w in data["weeks"]]
        + ["", "---", f"生成器：Run Harbor {VERSION} · 示例数据，不代表真实经营结果。", ""]
    )
    manifest = {
        "format": "run-harbor-weekly-report.v1",
        "task": task_name,
        "sample": True,
        "draft": bool(draft or not gate),
        "formal": bool(gate),
        "totals": totals,
        "weeks": data["weeks"],
        "checksum_source": "local_sample_v1",
        "publication_gate": gate,
    }
    return report, manifest


def local_judgment(task: dict, steps: list[dict]) -> dict:
    kinds = [step_handler(step["name"]) for step in steps]
    unknowns = sum(1 for kind in kinds if kind == "generic")
    blockers = sum(1 for step in steps if step["status"] in ("failed", "running"))
    score = min(100, 15 + unknowns * 20 + blockers * 25 + max(0, len(steps) - 3) * 5)
    level = "high" if score >= 60 else "medium" if score >= 30 else "low"
    reasons = [
        f"共 {len(steps)} 个步骤，其中 {unknowns} 个没有专用业务处理器，只能生成记录文件。",
        f"当前有 {blockers} 个失败或运行中的步骤需要人工关注。",
        "任务包含数据、摘要或报告步骤时，成品会保留示例数据标记。",
    ]
    return {
        "decision": level,
        "label": {"high": "需要人工复核", "medium": "建议复核", "low": "可按默认流程运行"}[level],
        "score": score,
        "reasons": reasons,
        "evidence": [{"kind": "task", "ref": task["id"], "quote": task["name"]}],
        "needs_review": [
            item for item in (["确认通用步骤的实际产出"] if unknowns else []) + (["处理失败或运行中的步骤"] if blockers else [])
        ],
        "generated_by": "local_rules_v1",
    }


def local_explanation(task: dict, run: dict | None, steps: list[dict], checkpoints: list[dict]) -> dict:
    done = sum(1 for step in steps if step["status"] == "done")
    lines = [f"任务「{task['name']}」当前有 {done}/{len(steps)} 个步骤完成。"]
    if run is None:
        lines.append("还没有运行记录；创建运行后会从第一个步骤开始，并按检查点间隔保存状态。")
    else:
        lines.append(f"最近运行 {run['id']} 状态为 {status_label(run['status'])}，错误信息：{run.get('last_error') or '无'}。")
        if checkpoints:
            lines.append(f"最近检查点在步骤 {checkpoints[-1]['cursor']}，恢复时会从这里继续。")
        else:
            lines.append("还没有检查点；如果运行中断，会从最早未完成步骤重新开始。")
    failed = [step["name"] for step in steps if step["status"] == "failed"]
    if failed:
        lines.append("失败步骤：" + "、".join(failed) + "。先修复原因，再点“重试失败步骤”。")
    return {
        "markdown": "\n\n".join(lines),
        "sources": [
            {"kind": "task", "ref": task["id"], "label": task["name"]},
            *([{"kind": "run", "ref": run["id"], "label": status_label(run["status"])}] if run else []),
            *[{"kind": "checkpoint", "ref": str(item["cursor"]), "label": item["created_at"]} for item in checkpoints[-3:]],
        ],
        "generated_by": "local_rules_v1",
    }


def local_plan(task: dict, steps: list[dict], artifacts: list[dict], checkpoints: list[dict]) -> dict:
    trace = [
        {
            "round": 1,
            "action": "tool",
            "tool": "task_snapshot",
            "args": {"task_id": task["id"]},
            "observation": {"status": task["status"], "steps": [{"name": s["name"], "status": s["status"]} for s in steps]},
        },
        {
            "round": 2,
            "action": "tool",
            "tool": "list_artifacts",
            "args": {"task_id": task["id"]},
            "observation": {"count": len(artifacts), "names": [a["name"] for a in artifacts]},
        },
        {
            "round": 3,
            "action": "finish",
            "summary": (
                f"已核对 {len(steps)} 个步骤和 {len(artifacts)} 个产物；"
                f"检查点 {len(checkpoints)} 个。建议先补齐失败步骤，再导出成品。"
            ),
        },
    ]
    return {"trace": trace, "stop_reason": "local_fallback_complete", "generated_by": "local_rules_v1"}


def apply_generated_summary(task_name: str, draft: str, data: dict | None = None) -> str:
    draft = str(draft or "").strip()
    if not draft:
        raise ValueError("生成内容不能为空")
    if len(draft) > 20000:
        raise ValueError("生成内容过长")
    header = f"# {task_name} · AI 生成摘要\n\n"
    footer = "\n\n---\n说明：本摘要由用户模型生成，保存前已由用户确认；数字以运行产物中的示例数据为准。\n"
    if draft.startswith("# "):
        return draft + footer
    if data:
        footer = (
            f"\n\n---\n数据核对：周报总数 {data['totals']['reports']}、阻塞项 {data['totals']['blocked']}、"
            f"累计工时 {data['totals']['hours']}。数字来自本地数据产物，不由模型改写。\n"
        )
    return header + draft + footer


def clone(value):
    """Small helper used by tests and adapters."""
    return json.loads(json.dumps(value, ensure_ascii=False))
