"""Durable, step-at-a-time execution for the weekly-report slice.

The engine intentionally runs one step per invocation.  The HTTP workbench and
the CLI worker call it; no hidden daemon is required to keep the state machine
honest.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from . import domain


class Engine:
    def __init__(self, store):
        self.store = store

    def recover(self):
        return self.store.interrupt_stale()

    def advance(self, run_id):
        run = self.store.get_run(run_id)
        if not run:
            raise ValueError("运行不存在")
        self.store.claim_run(run_id, lease_seconds=60)
        steps = self.store.get_steps(run_id)
        pending = domain.next_step(steps)
        if pending is None:
            self.store.finish_step(run_id, len(steps) - 1, len(steps), 1, {"artifacts": []}, self._checkpoint_state(run_id, len(steps)))
            return self.store.get_run(run_id)
        step = self.store.start_step(run_id, pending["idx"])
        try:
            output = self._execute_step(run_id, step, steps)
        except Exception as exc:
            self.store.fail_step(run_id, step["idx"], str(exc) or exc.__class__.__name__)
            raise
        task = self.store.get_task(run["task_id"])
        cursor = step["idx"] + 1
        return self.store.finish_step(
            run_id,
            step["idx"],
            cursor,
            task["checkpoint_every"],
            output,
            self._checkpoint_state(run_id, cursor),
        )

    def advance_to_end(self, run_id, limit=30):
        result = None
        for _ in range(limit):
            result = self.advance(run_id)
            if result["status"] in domain.FINAL_RUN_STATUSES:
                break
        return result

    def _execute_step(self, run_id, step, steps):
        run = self.store.get_run(run_id)
        task = self.store.get_task(run["task_id"])
        handler = domain.step_handler(step["name"])
        artifacts = []
        if handler == "data":
            data = domain.sample_weekly_data(task["name"])
            artifacts.append(self._write_artifact(task["id"], run_id, step["idx"], "weekly-data.json", data))
        elif handler == "summary":
            data = self._read_data(run_id)
            summary = domain.local_summary(task["name"], data)
            artifacts.append(
                self._write_artifact(task["id"], run_id, step["idx"], "weekly-summary.md", summary["markdown"].encode("utf-8"), ".md")
            )
        elif handler == "report":
            data = self._read_data(run_id)
            summary = self._read_summary(run_id)
            report, manifest = domain.build_report(task["name"], data, summary)
            artifacts.append(
                self._write_artifact(task["id"], run_id, step["idx"], "weekly-report.md", report.encode("utf-8"), ".md")
            )
            artifacts.append(
                self._write_artifact(task["id"], run_id, step["idx"], "weekly-report.json", manifest)
            )
        else:
            note = {
                "step": step["name"],
                "note": "该步骤没有专用业务处理器；只记录本次执行事实，不声称生成了业务成品。",
                "at": domain.now_iso(),
            }
            artifacts.append(
                self._write_artifact(task["id"], run_id, step["idx"], f"step-{step['idx'] + 1}-note.json", note)
            )
        return {
            "handler": handler,
            "artifacts": [item["name"] for item in artifacts],
            "finished_at": domain.now_iso(),
        }

    def _read_data(self, run_id):
        item = self.store.artifact_for_step(run_id, self._find_step_index(run_id, "data"), "weekly-data.json")
        if not item:
            raise ValueError("摘要/报告步骤需要同一次运行中先完成数据步骤")
        return json.loads(Path(item["path"]).read_text(encoding="utf-8"))

    def _read_summary(self, run_id):
        item = self.store.artifact_for_step(run_id, self._find_step_index(run_id, "summary"), "weekly-summary.md")
        if not item:
            raise ValueError("导出报告需要同一次运行中先完成摘要步骤")
        return Path(item["path"]).read_text(encoding="utf-8")

    def _find_step_index(self, run_id, handler):
        for step in self.store.get_steps(run_id):
            if domain.step_handler(step["name"]) == handler:
                return step["idx"]
        labels = {"data": "数据", "summary": "摘要", "report": "报告"}
        raise ValueError(f"未找到{labels.get(handler, handler)}步骤")

    def _write_artifact(self, task_id, run_id, step_index, name, payload, suffix=None):
        existing = self.store.artifact_for_step(run_id, step_index, name)
        if existing and Path(existing["path"]).exists():
            return existing
        folder = self.store.data_dir / run_id
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / name
        raw = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        temp = target.with_suffix(target.suffix + ".tmp")
        temp.write_bytes(raw)
        os.replace(temp, target)
        digest = hashlib.sha256(raw).hexdigest()
        if existing:
            return self.store.refresh_artifact(existing["id"], target, len(raw), digest)
        return self.store.add_artifact(task_id, run_id, step_index, name, target, len(raw), digest)

    def _checkpoint_state(self, run_id, cursor):
        run = self.store.get_run(run_id)
        steps = self.store.get_steps(run_id)
        return {
            "run_id": run_id,
            "task_id": run["task_id"],
            "cursor": cursor,
            "steps": [{"idx": s["idx"], "name": s["name"], "status": s["status"]} for s in steps],
            "artifacts": [
                {"name": a["name"], "sha256": a["sha256"], "bytes": a["bytes"]}
                for a in self.store.list_artifacts(run_id=run_id)
            ],
            "saved_at": domain.now_iso(),
        }
