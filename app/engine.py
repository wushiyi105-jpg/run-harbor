"""Durable, step-at-a-time execution for the weekly-report slice.

The engine intentionally runs one step per invocation.  The HTTP workbench and
the CLI worker call it; no hidden daemon is required to keep the state machine
honest.  Every invocation claims a fresh fencing token.  Artifacts are written
to a staging directory and become visible only when the matching step commits.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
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
        if run["status"] == "awaiting_model":
            return run
        # Sweep orphan objects and stale staging dirs before taking a new
        # generation; a live lease is preserved by the store.
        self.store.cleanup_run_storage(run_id)
        run = self.store.claim_run(run_id, lease_seconds=60)
        token = run["lease_token"]
        steps = self.store.get_steps(run_id)
        pending = domain.next_step(steps)
        if pending is None:
            if self.store.has_model_publication(run_id):
                return self.store.complete_run(run_id, token)
            return self.store.await_model(run_id, token, "模型任务不可用或尚未发布：正式周报需要模型生成摘要与模型判断")
        step = self.store.start_step(run_id, pending["idx"], token)
        if step["status"] == "done":
            return self.store.get_run(run_id)
        staged = []
        try:
            output, staged = self._execute_step(run_id, step, steps, token)
        except Exception as exc:
            self._cleanup_staged(staged)
            self._cleanup_token(run_id, token)
            self.store.fail_step(run_id, step["idx"], token, str(exc) or exc.__class__.__name__)
            raise
        task = self.store.get_task(run["task_id"])
        cursor = step["idx"] + 1
        requires_model = any(domain.step_handler(item["name"]) == "report" for item in steps)
        final_status = "completed"
        final_note = None
        if cursor >= len(steps) and requires_model and not self.store.has_model_publication(run_id):
            final_status = "awaiting_model"
            final_note = "本地步骤已完成；正式周报等待模型生成摘要并判断发布"
        try:
            return self.store.finish_step(
                run_id,
                step["idx"],
                token,
                cursor,
                task["checkpoint_every"],
                output,
                staged,
                final_status=final_status,
                final_note=final_note,
            )
        except Exception:
            self._cleanup_staged(staged)
            self._cleanup_token(run_id, token)
            raise

    def advance_to_end(self, run_id, limit=30):
        result = None
        for _ in range(limit):
            result = self.advance(run_id)
            if result["status"] in domain.FINAL_RUN_STATUSES or result["status"] == "awaiting_model":
                break
        return result

    def _execute_step(self, run_id, step, steps, token):
        run = self.store.get_run(run_id)
        task = self.store.get_task(run["task_id"])
        handler = domain.step_handler(step["name"])
        artifacts = []
        if handler == "data":
            data = domain.sample_weekly_data(task["name"])
            artifacts.append(self._stage_artifact(run_id, token, step["idx"], "weekly-data.json", data))
        elif handler == "summary":
            data = self._read_data(run_id)
            summary = domain.local_summary(task["name"], data)
            draft = (
                f"# {task['name']} · 周报摘要草稿\n\n"
                "> 本地规则草稿，未调用模型；不能作为正式发布依据。\n\n"
                + summary["markdown"]
            ).encode("utf-8")
            artifacts.append(
                self._stage_artifact(run_id, token, step["idx"], "weekly-summary.draft.md", draft, ".md")
            )
        elif handler == "report":
            if self.store.has_model_publication(run_id):
                return {
                    "handler": handler,
                    "artifacts": [],
                    "already_published": True,
                    "finished_at": domain.now_iso(),
                }, []
            data = self._read_data(run_id)
            summary = self._read_summary(run_id)
            report, manifest = domain.build_report(task["name"], data, summary, draft=True)
            artifacts.append(
                self._stage_artifact(run_id, token, step["idx"], "weekly-report.draft.md", report.encode("utf-8"), ".md")
            )
            artifacts.append(
                self._stage_artifact(run_id, token, step["idx"], "weekly-report.draft.json", manifest)
            )
        else:
            note = {
                "step": step["name"],
                "note": "该步骤没有专用业务处理器；只记录本次执行事实，不声称生成了业务成品。",
                "at": domain.now_iso(),
            }
            artifacts.append(
                self._stage_artifact(run_id, token, step["idx"], f"step-{step['idx'] + 1}-note.json", note)
            )
        return {
            "handler": handler,
            "artifacts": [item["name"] for item in artifacts],
            "finished_at": domain.now_iso(),
        }, artifacts

    def _read_data(self, run_id):
        item = self.store.artifact_for_step(run_id, self._find_step_index(run_id, "data"), "weekly-data.json")
        if not item:
            raise ValueError("摘要/报告步骤需要同一次运行中先完成数据步骤")
        return json.loads(Path(item["path"]).read_text(encoding="utf-8"))

    def _read_summary(self, run_id):
        step_index = self._find_step_index(run_id, "summary")
        for name in ("weekly-summary.draft.md", "weekly-summary.md"):
            item = self.store.artifact_for_step(run_id, step_index, name)
            if item:
                return Path(item["path"]).read_text(encoding="utf-8")
        raise ValueError("导出报告需要同一次运行中先完成摘要步骤")

    def _find_step_index(self, run_id, handler):
        for step in self.store.get_steps(run_id):
            if domain.step_handler(step["name"]) == handler:
                return step["idx"]
        labels = {"data": "数据", "summary": "摘要", "report": "报告"}
        raise ValueError(f"未找到{labels.get(handler, handler)}步骤")

    def _stage_artifact(self, run_id, token, step_index, name, payload, suffix=None):
        folder = self.store.data_dir / run_id / ".staging" / token
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"{step_index}-{name}"
        raw = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        temp = target.with_suffix(target.suffix + ".tmp")
        temp.write_bytes(raw)
        os.replace(temp, target)
        return {
            "name": name,
            "staging_path": str(target),
            "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
        }

    def _cleanup_staged(self, staged):
        for item in staged:
            path = Path(str(item.get("staging_path") or ""))
            try:
                if path.exists():
                    path.unlink()
                parent = path.parent
                if parent.exists() and not any(parent.iterdir()):
                    parent.rmdir()
            except OSError:
                pass

    def _cleanup_token(self, run_id, token):
        folder = self.store.data_dir / run_id / ".staging" / token
        shutil.rmtree(folder, ignore_errors=True)
