import copy
from datetime import datetime, timezone

TITLE = "Run Harbor"
TAGLINE = "让长任务带检查点运行，失败后从最近检查点恢复，而不是从头再来。"
KIND = "durable_run"
FIELDS = [
    {"name": "task", "label": "任务名称", "type": "text", "required": True, "placeholder": "批量生成周报"},
    {"name": "steps", "label": "步骤（每行一个）", "type": "textarea", "required": True, "placeholder": "拉取数据\n生成摘要\n导出文件"},
    {"name": "checkpoint_every", "label": "每几步存检查点", "type": "number", "required": True, "placeholder": "1"},
]
ACTIONS = [{"value": "advance", "label": "推进下一步"}, {"value": "resume", "label": "从检查点恢复"}]


def _steps(raw):
    items = [line.strip() for line in str(raw).splitlines() if line.strip()]
    if not items:
        raise ValueError("至少需要一个步骤")
    return items


def create(p, existing=None):
    steps = _steps(p.get("steps", ""))
    every = int(p.get("checkpoint_every") or 1)
    if every < 1:
        raise ValueError("检查点间隔必须大于 0")
    return {
        "task": p.get("task", ""),
        "steps": [{"index": i, "name": name, "status": "pending"} for i, name in enumerate(steps)],
        "cursor": 0,
        "checkpoint_every": every,
        "checkpoints": [],
        "status": "pending",
        "summary": f"{p.get('task', '')}: 0/{len(steps)}",
    }


def act(record, action, form):
    result = copy.deepcopy(record["result"])
    if action == "advance":
        if result["cursor"] >= len(result["steps"]):
            result["status"] = "completed"
            return result
        step = result["steps"][result["cursor"]]
        step["status"] = "done"
        result["cursor"] += 1
        if result["cursor"] % result["checkpoint_every"] == 0 or result["cursor"] == len(result["steps"]):
            result["checkpoints"].append({"cursor": result["cursor"], "at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
        result["status"] = "completed" if result["cursor"] == len(result["steps"]) else "running"
        result["summary"] = f"{result['task']}: {result['cursor']}/{len(result['steps'])}"
        return result
    if action == "resume":
        if not result["checkpoints"]:
            raise ValueError("还没有可用检查点")
        result["cursor"] = result["checkpoints"][-1]["cursor"]
        result["status"] = "running"
        result["summary"] = f"{result['task']}: 从检查点 {result['cursor']} 恢复"
        return result
    raise ValueError("未知操作")


def demo():
    created = create({"task": "批量生成周报", "steps": "拉取数据\n生成摘要\n导出文件", "checkpoint_every": "1"})
    record = {"result": created}
    first = act(record, "advance", {})
    return {"created": created, "advanced": first, "resumed": act({"result": first}, "resume", {})}
