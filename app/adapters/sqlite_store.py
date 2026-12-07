"""SQLite adapter for tasks, runs, checkpoints, artifacts and AI receipts."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .. import domain
from ..migrations import migrate


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _plus(seconds: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat(timespec="seconds")


def _today_utc() -> str:
    return datetime.now(timezone.utc).date().isoformat()


class Store:
    def __init__(self, path=None, data_dir=None):
        self.path = Path(path or os.environ.get("APP_DB", "data/app.db"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.data_dir = Path(data_dir or os.environ.get("APP_DATA", str(self.path.parent / "artifacts")))
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._init()

    def _conn(self):
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 10000")
        return conn

    def _init(self):
        with self._conn() as conn:
            # WAL is persistent for the database; setting it on every new
            # connection would compete with an in-flight writer.
            conn.execute("PRAGMA journal_mode = WAL")
            migrate(conn)

    def schema_version(self) -> int:
        with self._conn() as conn:
            row = conn.execute("SELECT MAX(version) AS v FROM schema_migrations").fetchone()
        return int(row["v"] or 0) if row else 0

    @staticmethod
    def _set(conn, key, value):
        conn.execute("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    @staticmethod
    def _setting(conn, key, default=None):
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    @staticmethod
    def _lease_valid(run, now):
        return bool(run["lease_until"]) and run["lease_until"] > now

    # ---------- tasks ----------

    def create_task(self, name, steps, checkpoint_every):
        task_id = uuid.uuid4().hex[:12]
        now = _now()
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO tasks (id, name, steps, checkpoint_every, status, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, 'draft', ?, ?)",
                (task_id, name, json.dumps(steps, ensure_ascii=False), int(checkpoint_every), now, now),
            )
            self._event(conn, "任务已创建", task_id=task_id)
        return self.get_task(task_id)

    def get_task(self, task_id):
        with self._conn() as conn:
            row = conn.execute(
                "SELECT t.*, (SELECT COUNT(*) FROM artifacts a WHERE a.task_id=t.id) AS artifact_count,"
                " (SELECT COUNT(*) FROM runs r WHERE r.task_id=t.id) AS run_count"
                " FROM tasks t WHERE t.id = ?",
                (task_id,),
            ).fetchone()
        return self._task_row(row) if row else None

    def list_tasks(self, limit=50):
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT t.*, (SELECT COUNT(*) FROM artifacts a WHERE a.task_id=t.id) AS artifact_count,"
                " (SELECT COUNT(*) FROM runs r WHERE r.task_id=t.id) AS run_count"
                " FROM tasks t ORDER BY t.updated_at DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        return [self._task_row(row) for row in rows]

    def update_task_status(self, task_id, status):
        with self._conn() as conn:
            conn.execute("UPDATE tasks SET status=?, updated_at=? WHERE id=?", (status, _now(), task_id))

    # ---------- runs ----------

    def create_run(self, task_id):
        task = self.get_task(task_id)
        if not task:
            raise ValueError("任务不存在")
        run_id = uuid.uuid4().hex[:12]
        now = _now()
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO runs (id, task_id, status, cursor, attempt, max_attempts, previous_run_id, created_at)"
                " VALUES (?, ?, 'queued', 0, 1, ?, ?, ?)",
                (run_id, task_id, domain.MAX_ATTEMPTS, task.get("latest_run_id"), now),
            )
            for index, name in enumerate(task["steps"]):
                conn.execute(
                    "INSERT INTO run_steps (id, run_id, idx, name, status) VALUES (?, ?, ?, ?, 'pending')",
                    (uuid.uuid4().hex[:12], run_id, index, name),
                )
            conn.execute(
                "UPDATE tasks SET status='queued', latest_run_id=?, updated_at=? WHERE id=?",
                (run_id, now, task_id),
            )
            self._event(conn, f"运行 {run_id} 已进入队列", task_id=task_id, run_id=run_id)
            conn.commit()
        return self.get_run(run_id)

    def get_run(self, run_id):
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        return self._run_row(row) if row else None

    def list_runs(self, task_id=None, limit=50):
        with self._conn() as conn:
            if task_id:
                rows = conn.execute(
                    "SELECT r.*, t.name AS task_name FROM runs r JOIN tasks t ON t.id=r.task_id"
                    " WHERE r.task_id=? ORDER BY r.created_at DESC LIMIT ?",
                    (task_id, int(limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT r.*, t.name AS task_name FROM runs r JOIN tasks t ON t.id=r.task_id"
                    " ORDER BY r.created_at DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()
        return [self._run_row(row) for row in rows]

    def get_steps(self, run_id):
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM run_steps WHERE run_id=? ORDER BY idx", (run_id,)).fetchall()
        return [self._step_row(row) for row in rows]

    def claim_run(self, run_id, lease_seconds=60):
        """Claim one execution generation and return the run with a fencing token."""
        now = _now()
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            if not row:
                conn.rollback()
                raise ValueError("运行不存在")
            status = row["status"]
            if status == "running" and self._lease_valid(row, now):
                conn.rollback()
                raise ValueError("运行已被另一个执行者领取")
            if status not in ("queued", "running"):
                conn.rollback()
                raise ValueError(f"当前状态不能推进：{domain.status_label(status)}")
            if status == "running":
                # The previous lease is gone. Invalidate any in-flight step before
                # handing the run to a new generation.
                conn.execute(
                    "UPDATE run_steps SET status='pending', lease_token=NULL, started_at=NULL, finished_at=NULL"
                    " WHERE run_id=? AND status='running'",
                    (run_id,),
                )
                self._event(conn, "租约已过期，旧执行代际失效", task_id=row["task_id"], run_id=run_id, level="warn")
            token = uuid.uuid4().hex
            generation = int(row["generation"] or 0) + 1
            changed = conn.execute(
                "UPDATE runs SET status='running', lease_until=?, heartbeat_at=?, lease_token=?, generation=?,"
                " started_at=COALESCE(started_at, ?), finished_at=NULL WHERE id=? AND status=? AND generation=?",
                (_plus(lease_seconds), now, token, generation, now, run_id, status, int(row["generation"] or 0)),
            )
            if changed.rowcount != 1:
                conn.rollback()
                raise ValueError("运行代际已变化，领取失败")
            conn.execute(
                "UPDATE tasks SET status='running', updated_at=? WHERE id=?",
                (now, row["task_id"]),
            )
            self._event(conn, "执行者已领取运行", task_id=row["task_id"], run_id=run_id)
            conn.commit()
        self.cleanup_run_storage(run_id, keep_token=token)
        return self.get_run(run_id)

    def heartbeat(self, run_id, token, lease_seconds=60):
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            run = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            now = _now()
            if not run or run["status"] != "running" or run["lease_token"] != token or not self._lease_valid(run, now):
                conn.rollback()
                raise ValueError("领取已失效，心跳被拒绝")
            conn.execute("UPDATE runs SET lease_until=?, heartbeat_at=? WHERE id=?", (_plus(lease_seconds), now, run_id))
            conn.commit()

    def start_step(self, run_id, idx, token):
        now = _now()
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            run = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            if not run:
                conn.rollback()
                raise ValueError("运行不存在")
            if run["status"] != "running" or run["lease_token"] != token or not self._lease_valid(run, now):
                conn.rollback()
                raise ValueError("领取已失效，不能启动步骤")
            step = conn.execute("SELECT * FROM run_steps WHERE run_id=? AND idx=?", (run_id, idx)).fetchone()
            if not step:
                conn.rollback()
                raise ValueError("步骤不存在")
            if step["status"] == "done":
                conn.commit()
                return self._step_row(step)
            if step["status"] in ("failed", "cancelled"):
                conn.rollback()
                raise ValueError("步骤不在可执行状态")
            changed = conn.execute(
                "UPDATE run_steps SET status='running', lease_token=?, started_at=?, finished_at=NULL, error=NULL"
                " WHERE run_id=? AND idx=? AND status IN ('pending','running')"
                " AND (lease_token IS NULL OR lease_token=?)",
                (token, now, run_id, idx, token),
            )
            if changed.rowcount != 1:
                conn.rollback()
                raise ValueError("步骤已被另一个执行代际持有")
            self._event(conn, f"开始步骤 {idx + 1}：{step['name']}", task_id=run["task_id"], run_id=run_id)
            conn.commit()
        return next(s for s in self.get_steps(run_id) if s["idx"] == idx)

    def finish_step(
        self,
        run_id,
        idx,
        token,
        cursor,
        checkpoint_every,
        output,
        artifacts=None,
        final_status="completed",
        final_note=None,
    ):
        """Commit a step and publish only artifacts written under this lease.

        Artifact files become immutable versioned objects while this write
        transaction is held.  If the transaction loses a race, the newly
        published objects are removed; previously committed rows and files are
        left untouched.
        """
        artifacts = artifacts or []
        now = _now()
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            run = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            if not run:
                conn.rollback()
                raise ValueError("运行不存在")
            if run["status"] != "running" or run["lease_token"] != token or not self._lease_valid(run, now):
                conn.rollback()
                raise ValueError("领取已失效，不能提交完成步骤")
            if int(cursor) != int(idx) + 1:
                conn.rollback()
                raise ValueError("步骤游标不一致")
            step = conn.execute("SELECT * FROM run_steps WHERE run_id=? AND idx=?", (run_id, idx)).fetchone()
            if not step or step["status"] != "running" or step["lease_token"] != token:
                conn.rollback()
                raise ValueError("步骤不属于当前执行代际")
            steps = conn.execute("SELECT * FROM run_steps WHERE run_id=? ORDER BY idx", (run_id,)).fetchall()
            total = len(steps)
            undo = self._publish_artifacts(conn, run, idx, token, artifacts)
            try:
                step_changed = conn.execute(
                    "UPDATE run_steps SET status='done', output=?, finished_at=?, lease_token=NULL"
                    " WHERE run_id=? AND idx=? AND status='running' AND lease_token=?",
                    (json.dumps(output, ensure_ascii=False), now, run_id, idx, token),
                )
                if step_changed.rowcount != 1:
                    raise ValueError("步骤不在当前执行代际，不能写入完成状态")
                finished = int(cursor) >= total
                effective_status = final_status if finished else "running"
                if finished and effective_status not in ("completed", "awaiting_model"):
                    raise ValueError("最终运行状态无效")
                run_changed = conn.execute(
                    "UPDATE runs SET cursor=?, status=?, lease_until=NULL, lease_token=NULL, heartbeat_at=?,"
                    " finished_at=?, last_error=? WHERE id=? AND status='running' AND lease_token=?",
                    (
                        int(cursor),
                        effective_status,
                        now,
                        now if finished else None,
                        str(final_note)[:1000] if finished and final_note else None,
                        run_id,
                        token,
                    ),
                )
                if run_changed.rowcount != 1:
                    raise ValueError("运行已被取消或新执行代际接管，不能写入完成状态")
                if not finished and int(cursor) > 0 and int(cursor) % max(1, int(checkpoint_every)) == 0:
                    self._save_checkpoint_tx(conn, run, int(cursor), token, now)
                    self._event(conn, f"已保存检查点：步骤 {cursor}", run_id=run_id)
                self._event(
                    conn,
                    "运行完成"
                    if effective_status == "completed"
                    else "步骤完成，等待模型发布正式周报"
                    if finished
                    else f"步骤 {idx + 1} 完成",
                    task_id=run["task_id"],
                    run_id=run_id,
                    level="warn" if effective_status == "awaiting_model" else "info",
                )
                conn.execute(
                    "UPDATE tasks SET status=?, updated_at=? WHERE id=?",
                    (effective_status if finished else "running", now, run["task_id"]),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                self._undo_artifacts(undo)
                raise
        self.cleanup_run_storage(run_id)
        return self.get_run(run_id)

    def complete_run(self, run_id, token):
        now = _now()
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            run = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            if not run or run["status"] != "running" or run["lease_token"] != token or not self._lease_valid(run, now):
                conn.rollback()
                raise ValueError("领取已失效，不能完成运行")
            total = conn.execute("SELECT COUNT(*) AS c FROM run_steps WHERE run_id=?", (run_id,)).fetchone()["c"]
            changed = conn.execute(
                "UPDATE runs SET status='completed', cursor=?, lease_until=NULL, lease_token=NULL,"
                " heartbeat_at=?, finished_at=?, last_error=NULL WHERE id=? AND status='running' AND lease_token=?",
                (int(total), now, now, run_id, token),
            )
            if changed.rowcount != 1:
                conn.rollback()
                raise ValueError("运行已被取消或新执行代际接管")
            conn.execute("UPDATE tasks SET status='completed', updated_at=? WHERE id=?", (now, run["task_id"]))
            self._event(conn, "运行完成", task_id=run["task_id"], run_id=run_id)
            conn.commit()
        return self.get_run(run_id)

    def await_model(self, run_id, token, message):
        """Finish local steps but refuse to claim the business result is complete."""
        now = _now()
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            run = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            if not run or run["status"] != "running" or run["lease_token"] != token or not self._lease_valid(run, now):
                conn.rollback()
                raise ValueError("领取已失效，不能进入等待模型")
            total = conn.execute("SELECT COUNT(*) AS c FROM run_steps WHERE run_id=?", (run_id,)).fetchone()["c"]
            changed = conn.execute(
                "UPDATE runs SET status='awaiting_model', cursor=?, lease_until=NULL, lease_token=NULL,"
                " heartbeat_at=?, finished_at=?, last_error=? WHERE id=? AND status='running' AND lease_token=?",
                (int(total), now, now, str(message)[:1000], run_id, token),
            )
            if changed.rowcount != 1:
                conn.rollback()
                raise ValueError("运行已被取消或新执行代际接管")
            conn.execute("UPDATE tasks SET status='awaiting_model', updated_at=? WHERE id=?", (now, run["task_id"]))
            self._event(conn, str(message), task_id=run["task_id"], run_id=run_id, level="warn")
            conn.commit()
        return self.get_run(run_id)

    def model_publication(self, run_id):
        """Return the formal manifest only when its gate proves model publication."""
        item = self.artifact_for_step(run_id, 900, "weekly-report.json")
        if not item:
            return None
        try:
            manifest = json.loads(Path(item["path"]).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        gate = manifest.get("publication_gate")
        if not isinstance(gate, dict) or not gate.get("judge_ai_run_id") or not gate.get("summary_digest"):
            return None
        if manifest.get("formal") is not True:
            return None
        return {"manifest": manifest, "artifact": item}

    def has_model_publication(self, run_id):
        return self.model_publication(run_id) is not None

    def publish_model_bundle(self, task_id, run_id, contents, gate, step_index=900):
        """Atomically recheck the publication snapshot, write the bundle and complete the run.

        ``Assistant.apply_generate`` performs the user-facing checks first.  Those
        checks read the task, run, data/draft artifacts and model receipts through
        separate connections, so a concurrent retry, an artifact rewrite or a new
        judgment can land between the checks and the commit.  This method takes an
        immediate write lock, re-reads every input, recomputes the core digest and
        rebuilds the three files, then writes the artifacts and marks the run/task
        complete in the same transaction.  A changed snapshot is rejected; an
        identical repeat confirmation is idempotent.  A crash or failed statement
        rolls the whole package back and removes the unregistered files.
        """
        if not isinstance(contents, dict) or not contents:
            raise ValueError("正式发布内容不能为空")
        if not isinstance(gate, dict):
            raise TypeError("正式发布门禁不能为空")
        prepared = []
        for name, content in contents.items():
            if not name or name in (".", "..") or Path(name).name != name or "/" in name or "\\" in name:
                raise ValueError("产物名称无效")
            raw = content if isinstance(content, bytes) else str(content).encode("utf-8")
            prepared.append((name, raw))
        published = []
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                task = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
                if not task:
                    raise ValueError("任务不存在")
                run = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
                if not run or run["task_id"] != task_id:
                    raise ValueError("运行不存在或不属于当前任务")
                if run["status"] not in ("awaiting_model", "completed"):
                    raise ValueError("运行尚未进入等待模型或已完成，不能发布正式周报")

                data_row = self._artifact_row_tx(conn, run_id, "weekly-data.json")
                draft_row = self._artifact_row_tx(conn, run_id, "weekly-summary.draft.md")
                if not data_row or not draft_row:
                    raise ValueError("当前运行缺少数据或摘要草稿产物")
                data_sha = self._actual_sha(data_row["path"])
                draft_sha = self._actual_sha(draft_row["path"])
                if data_sha != str(gate.get("data_sha256", "")):
                    raise ValueError("当前运行数据在确认后已变化，请重新生成摘要")
                if draft_sha != str(gate.get("draft_summary_sha256", "")):
                    raise ValueError("当前摘要草稿在确认后已变化，请重新判断")

                generate = conn.execute("SELECT * FROM ai_runs WHERE id=?", (gate.get("generate_ai_run_id"),)).fetchone()
                if not generate or generate["capability"] != "generate" or generate["status"] != "completed":
                    raise ValueError("模型生成记录不存在或未完成")
                if generate["task_id"] != task_id or generate["run_id"] != run_id:
                    raise ValueError("模型生成不属于当前任务/运行")
                response = json.loads(generate["response"] or "{}")
                draft_text = str(response.get("markdown") or "").strip()
                if not draft_text or response.get("generated_by") != "model":
                    raise ValueError("正式报告只接受模型生成的摘要")
                summary_digest = domain.digest(draft_text)
                if summary_digest != str(gate.get("summary_digest", "")):
                    raise ValueError("模型摘要在确认后已变化，请重新判断")

                task_value = {
                    "id": task["id"],
                    "name": task["name"],
                    "steps": json.loads(task["steps"]),
                    "checkpoint_every": int(task["checkpoint_every"]),
                }
                core = domain.core_digest(task_value, run, data_sha, draft_sha, summary_digest)
                if core != str(gate.get("core_digest", "")):
                    raise ValueError("任务/运行/数据/摘要快照在确认后已变化，请重新生成并判断")

                latest = self._latest_publication_judgment_tx(
                    conn, task_id, run_id, str(generate["id"])
                )
                if not latest:
                    raise ValueError("正式报告需要当前摘要的模型判断")
                if latest["id"] != str(gate.get("judge_ai_run_id", "")):
                    raise ValueError("模型判断在确认后已变化，请重新确认")
                verdict = latest["response"]
                if verdict.get("summary_digest") != summary_digest or verdict.get("core_digest") != core:
                    raise ValueError("模型判断绑定的是旧摘要或旧运行状态")
                if verdict.get("decision") == "high":
                    raise ValueError("模型判断为 high，不能发布正式报告")
                if verdict.get("decision") not in ("low", "medium"):
                    raise ValueError("模型判断 verdict 非法，不能发布正式报告")
                if str(gate.get("verdict", "")) != str(verdict.get("decision", "")):
                    raise ValueError("发布门禁结论与当前模型判断不一致")

                data_value = json.loads(Path(data_row["path"]).read_text(encoding="utf-8"))
                summary = domain.apply_generated_summary(task["name"], draft_text, data_value)
                report, manifest = domain.build_report(task["name"], data_value, summary, gate=gate, draft=False)
                content_map = dict(prepared)
                if content_map.get("weekly-summary.md") != summary.encode("utf-8"):
                    raise ValueError("正式摘要内容与当前模型摘要不一致")
                if content_map.get("weekly-report.md") != report.encode("utf-8"):
                    raise ValueError("正式报告内容与当前数据不一致")
                try:
                    manifest_payload = json.loads(content_map.get("weekly-report.json", b"{}").decode("utf-8"))
                except ValueError as exc:
                    raise ValueError("正式 manifest 不是合法 JSON") from exc
                if manifest_payload != manifest:
                    raise ValueError("正式 manifest 与当前数据/门禁不一致")

                existing = self._artifact_row_tx(conn, run_id, "weekly-report.json", int(step_index))
                if existing:
                    try:
                        existing_manifest = json.loads(Path(existing["path"]).read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        existing_manifest = {}
                    existing_gate = existing_manifest.get("publication_gate") or {}
                    if not self._same_publication_gate(existing_gate, gate):
                        raise ValueError("当前运行已发布过另一份正式周报；拒绝重复发布")
                    already = True
                else:
                    already = False

                if not already:
                    objects = self.data_dir / run_id / "objects"
                    objects.mkdir(parents=True, exist_ok=True)
                    for name, raw in prepared:
                        target = objects / f"{int(step_index)}-{uuid.uuid4().hex[:12]}-{name}"
                        temp = objects / f".tmp-{uuid.uuid4().hex}"
                        temp.write_bytes(raw)
                        os.replace(temp, target)
                        published.append(target)
                        digest = hashlib.sha256(raw).hexdigest()
                        existing_artifact = conn.execute(
                            "SELECT * FROM artifacts WHERE run_id=? AND step_index=? AND name=?",
                            (run_id, int(step_index), name),
                        ).fetchone()
                        if existing_artifact:
                            conn.execute(
                                "UPDATE artifacts SET path=?, bytes=?, sha256=?, created_at=? WHERE id=?",
                                (str(target), len(raw), digest, _now(), existing_artifact["id"]),
                            )
                        else:
                            conn.execute(
                                "INSERT INTO artifacts"
                                " (id, run_id, task_id, step_index, name, path, bytes, sha256, created_at)"
                                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                (
                                    uuid.uuid4().hex[:12],
                                    run_id,
                                    task_id,
                                    int(step_index),
                                    name,
                                    str(target),
                                    len(raw),
                                    digest,
                                    _now(),
                                ),
                            )
                        self._event(conn, f"正式产物已发布：{name}", task_id=task_id, run_id=run_id)

                now = _now()
                total = conn.execute("SELECT COUNT(*) AS c FROM run_steps WHERE run_id=?", (run_id,)).fetchone()["c"]
                changed = conn.execute(
                    "UPDATE runs SET status='completed', cursor=?, lease_until=NULL, lease_token=NULL,"
                    " finished_at=?, last_error=NULL WHERE id=? AND status IN ('awaiting_model','completed')",
                    (int(total), now, run_id),
                )
                if changed.rowcount != 1:
                    raise ValueError("运行状态在发布时已变化，请刷新后重试")
                conn.execute("UPDATE tasks SET status='completed', updated_at=? WHERE id=?", (now, task_id))
                if not already:
                    self._event(conn, "模型发布完成，运行完成", task_id=task_id, run_id=run_id)
                conn.commit()
            except Exception:
                conn.rollback()
                for path in published:
                    try:
                        if path.exists():
                            path.unlink()
                    except OSError:
                        pass
                raise
        return [self.artifact_for_step(run_id, step_index, name) for name, _ in prepared]

    def _artifact_row_tx(self, conn, run_id, name, step_index=None):
        if step_index is None:
            return conn.execute(
                "SELECT * FROM artifacts WHERE run_id=? AND name=? ORDER BY step_index DESC, rowid DESC LIMIT 1",
                (run_id, name),
            ).fetchone()
        return conn.execute(
            "SELECT * FROM artifacts WHERE run_id=? AND step_index=? AND name=?",
            (run_id, int(step_index), name),
        ).fetchone()

    @staticmethod
    def _actual_sha(path):
        try:
            return hashlib.sha256(Path(path).read_bytes()).hexdigest()
        except OSError as exc:
            raise ValueError("发布快照文件不可读，请重新运行") from exc

    @staticmethod
    def _same_publication_gate(existing, expected):
        keys = ("generate_ai_run_id", "judge_ai_run_id", "summary_digest", "core_digest", "verdict")
        return all(str(existing.get(key, "")) == str(expected.get(key, "")) for key in keys)

    def _latest_publication_judgment_tx(self, conn, task_id, run_id, generate_ai_run_id):
        rows = conn.execute(
            "SELECT * FROM ai_runs WHERE task_id=? AND run_id=? AND capability='judge'"
            " AND status='completed' ORDER BY created_at DESC, rowid DESC LIMIT 60",
            (task_id, run_id),
        ).fetchall()
        for row in rows:
            try:
                response = json.loads(row["response"] or "{}")
            except ValueError:
                continue
            if str(response.get("generate_ai_run_id", "")) == generate_ai_run_id:
                return {"id": row["id"], "response": response}
        return None

    def fail_step(self, run_id, idx, token, message):
        now = _now()
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            run = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            if not run:
                conn.rollback()
                raise ValueError("运行不存在")
            if run["status"] != "running" or run["lease_token"] != token or not self._lease_valid(run, now):
                conn.rollback()
                return self.get_run(run_id)
            changed = conn.execute(
                "UPDATE runs SET status='failed', last_error=?, lease_until=NULL, lease_token=NULL, heartbeat_at=?, finished_at=?"
                " WHERE id=? AND status='running' AND lease_token=?",
                (str(message)[:1000], now, now, run_id, token),
            )
            if changed.rowcount != 1:
                conn.rollback()
                return self.get_run(run_id)
            conn.execute(
                "UPDATE run_steps SET status='failed', error=?, finished_at=?, lease_token=NULL"
                " WHERE run_id=? AND idx=? AND status='running' AND lease_token=?",
                (str(message)[:1000], now, run_id, idx, token),
            )
            conn.execute("UPDATE tasks SET status='failed', updated_at=? WHERE id=?", (now, run["task_id"]))
            self._event(conn, f"步骤 {idx + 1} 失败：{message}", task_id=run["task_id"], run_id=run_id, level="error")
            conn.commit()
        return self.get_run(run_id)

    def interrupt_stale(self):
        now = _now()
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                "SELECT * FROM runs WHERE status='running' AND (lease_until IS NULL OR lease_until < ?)", (now,)
            ).fetchall()
            for row in rows:
                conn.execute(
                    "UPDATE runs SET status='interrupted', lease_until=NULL, lease_token=NULL, last_error=? WHERE id=?",
                    ("执行进程在步骤完成前退出，等待从检查点恢复", row["id"]),
                )
                conn.execute(
                    "UPDATE run_steps SET status='pending', lease_token=NULL, started_at=NULL"
                    " WHERE run_id=? AND status='running'",
                    (row["id"],),
                )
                conn.execute("UPDATE tasks SET status='interrupted', updated_at=? WHERE id=?", (now, row["task_id"]))
                self._event(conn, "检测到中断的运行", task_id=row["task_id"], run_id=row["id"], level="warn")
            conn.commit()
        for row in rows:
            self.cleanup_run_storage(row["id"])
        return len(rows)

    def cancel_run(self, run_id):
        now = _now()
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            run = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            if not run:
                conn.rollback()
                raise ValueError("运行不存在")
            if run["status"] in ("completed", "cancelled"):
                conn.rollback()
                raise ValueError("已完成或已取消的运行不能再次取消")
            changed = conn.execute(
                "UPDATE runs SET status='cancelled', lease_until=NULL, lease_token=NULL, finished_at=?"
                " WHERE id=? AND status NOT IN ('completed','cancelled')",
                (now, run_id),
            )
            if changed.rowcount != 1:
                conn.rollback()
                raise ValueError("运行状态已改变，不能取消")
            conn.execute(
                "UPDATE run_steps SET status='cancelled', lease_token=NULL"
                " WHERE run_id=? AND status IN ('pending','running')",
                (run_id,),
            )
            conn.execute("UPDATE tasks SET status='cancelled', updated_at=? WHERE id=?", (now, run["task_id"]))
            self._event(conn, "运行已取消；未发送的步骤不会继续", task_id=run["task_id"], run_id=run_id, level="warn")
            conn.commit()
        self.cleanup_run_storage(run_id)
        return self.get_run(run_id)

    def retry_run(self, run_id):
        now = _now()
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            run = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            if not run:
                conn.rollback()
                raise ValueError("运行不存在")
            if run["status"] not in ("failed", "interrupted"):
                conn.rollback()
                raise ValueError("只有失败或中断的运行可以重试")
            if int(run["attempt"]) >= int(run["max_attempts"]):
                conn.rollback()
                raise ValueError("已达到最大重试次数")
            old_attempt = int(run["attempt"])
            new_attempt = old_attempt + 1
            conn.execute(
                "UPDATE run_steps SET status='pending', error=NULL, started_at=NULL, finished_at=NULL, lease_token=NULL"
                " WHERE run_id=? AND status IN ('failed','running')",
                (run_id,),
            )
            changed = conn.execute(
                "UPDATE runs SET status='queued', attempt=?, lease_until=NULL, lease_token=NULL, last_error=NULL, finished_at=NULL"
                " WHERE id=? AND status=? AND attempt=?",
                (new_attempt, run_id, run["status"], old_attempt),
            )
            if changed.rowcount != 1:
                conn.rollback()
                raise ValueError("运行状态已改变，重试未写入")
            conn.execute("UPDATE tasks SET status='queued', updated_at=? WHERE id=?", (now, run["task_id"]))
            self._event(
                conn,
                f"第 {new_attempt} 次尝试已排队",
                task_id=run["task_id"],
                run_id=run_id,
            )
            conn.commit()
        return self.get_run(run_id)

    def resume_run(self, run_id):
        now = _now()
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            run = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            if not run:
                conn.rollback()
                raise ValueError("运行不存在")
            if run["status"] != "interrupted":
                conn.rollback()
                raise ValueError("只有中断的运行可以恢复")
            attempt = int(run["attempt"])
            generation = int(run["generation"] or 0)
            cursor = self._resume_cursor(conn, run_id, attempt, generation)
            conn.execute(
                "UPDATE run_steps SET status='pending', error=NULL, started_at=NULL, finished_at=NULL, lease_token=NULL"
                " WHERE run_id=? AND idx>=? AND status!='done'",
                (run_id, cursor),
            )
            changed = conn.execute(
                "UPDATE runs SET status='queued', cursor=?, lease_until=NULL, lease_token=NULL, last_error=NULL, finished_at=NULL"
                " WHERE id=? AND status='interrupted' AND attempt=? AND generation=?",
                (cursor, run_id, attempt, generation),
            )
            if changed.rowcount != 1:
                conn.rollback()
                raise ValueError("运行代际已变化，恢复未写入")
            conn.execute("UPDATE tasks SET status='queued', updated_at=? WHERE id=?", (now, run["task_id"]))
            self._event(
                conn,
                f"从检查点 {cursor} 恢复；检查点之后的步骤会重新执行",
                task_id=run["task_id"],
                run_id=run_id,
            )
            conn.commit()
        return self.get_run(run_id)

    # ---------- checkpoints / artifacts ----------

    def _save_checkpoint_tx(self, conn, run, cursor, token, now):
        steps = conn.execute("SELECT * FROM run_steps WHERE run_id=? ORDER BY idx", (run["id"],)).fetchall()
        artifacts = conn.execute(
            "SELECT name, sha256, bytes FROM artifacts WHERE run_id=? ORDER BY step_index, name", (run["id"],)
        ).fetchall()
        state = {
            "run_id": run["id"],
            "task_id": run["task_id"],
            "attempt": int(run["attempt"]),
            "generation": int(run["generation"] or 0),
            "cursor": int(cursor),
            "steps": [
                {
                    "idx": step["idx"],
                    "name": step["name"],
                    "status": "done" if int(step["idx"]) < int(cursor) else step["status"],
                }
                for step in steps
            ],
            "artifacts": [
                {"name": item["name"], "sha256": item["sha256"], "bytes": item["bytes"]} for item in artifacts
            ],
            "saved_at": now,
        }
        payload = json.dumps(state, ensure_ascii=False, sort_keys=True)
        conn.execute(
            "INSERT INTO checkpoints"
            " (id, run_id, cursor, state, sha, created_at, lease_token, attempt, generation)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(run_id, cursor) DO UPDATE SET"
            " state=excluded.state, sha=excluded.sha, created_at=excluded.created_at,"
            " lease_token=excluded.lease_token, attempt=excluded.attempt, generation=excluded.generation",
            (
                uuid.uuid4().hex[:12],
                run["id"],
                int(cursor),
                payload,
                domain.digest(state),
                now,
                token,
                int(run["attempt"]),
                int(run["generation"] or 0),
            ),
        )

    def _resume_cursor(self, conn, run_id, attempt, generation):
        rows = conn.execute(
            "SELECT * FROM checkpoints WHERE run_id=? AND attempt=? AND generation=? ORDER BY cursor DESC, created_at DESC",
            (run_id, attempt, generation),
        ).fetchall()
        for row in rows:
            try:
                state = json.loads(row["state"])
            except (TypeError, ValueError):
                continue
            if (
                state.get("run_id") == run_id
                and int(state.get("attempt", -1)) == attempt
                and int(state.get("generation", -1)) == generation
                and int(state.get("cursor", -1)) == int(row["cursor"])
            ):
                steps = conn.execute(
                    "SELECT idx, status FROM run_steps WHERE run_id=? ORDER BY idx", (run_id,)
                ).fetchall()
                if int(row["cursor"]) > len(steps):
                    continue
                if all(step["status"] == "done" for step in steps[: int(row["cursor"])]):
                    return int(row["cursor"])
        steps = conn.execute("SELECT status FROM run_steps WHERE run_id=? ORDER BY idx", (run_id,)).fetchall()
        cursor = 0
        for step in steps:
            if step["status"] == "done":
                cursor += 1
            else:
                break
        return cursor

    def _publish_artifacts(self, conn, run, step_index, token, artifacts):
        """Move staged files to immutable versioned objects and point rows at them.

        The final object path is never reused.  A crash after ``os.replace`` but
        before the SQLite commit leaves an unreferenced object behind; the old
        committed artifact row still points at its untouched old object.  A
        restart can therefore serve the old file and hash, then sweep the
        unreferenced object.
        """
        published = []
        try:
            for item in artifacts:
                name = str(item.get("name") or "")
                staging = Path(str(item.get("staging_path") or ""))
                if not name or name in (".", "..") or Path(name).name != name or "/" in name or "\\" in name:
                    raise ValueError("产物名称无效")
                if not staging.exists():
                    raise ValueError(f"产物暂存文件不存在：{name}")
                target = self.data_dir / run["id"] / "objects" / f"{int(step_index)}-{uuid.uuid4().hex[:12]}-{name}"
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(staging, target)
                published.append(target)
                raw = target.read_bytes()
                digest = hashlib.sha256(raw).hexdigest()
                expected = item.get("sha256")
                if expected and expected != digest:
                    raise ValueError(f"产物哈希不一致：{name}")
                conn.execute(
                    "INSERT INTO artifacts"
                    " (id, run_id, task_id, step_index, name, path, bytes, sha256, created_at, lease_token, generation)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                    " ON CONFLICT(run_id, step_index, name) DO UPDATE SET"
                    " path=excluded.path, bytes=excluded.bytes, sha256=excluded.sha256,"
                    " lease_token=excluded.lease_token, generation=excluded.generation",
                    (
                        uuid.uuid4().hex[:12],
                        run["id"],
                        run["task_id"],
                        int(step_index),
                        name,
                        str(target),
                        len(raw),
                        digest,
                        _now(),
                        token,
                        int(run["generation"] or 0),
                    ),
                )
        except Exception:
            self._undo_artifacts(published)
            raise
        return published

    @staticmethod
    def _undo_artifacts(published):
        for target in published:
            try:
                if target.exists():
                    target.unlink()
            except OSError:
                pass

    def cleanup_run_storage(self, run_id, keep_token=None, after_snapshot=None):
        """Remove unreferenced objects, stale staging dirs and legacy temp files.

        The whole sweep holds SQLite's write lock.  ``finish_step`` and
        ``publish_generated_artifact`` also publish files and register their
        rows inside one write transaction, so a cleanup that starts before a
        publish cannot see or delete that publish's not-yet-committed object;
        a cleanup that starts after a publish sees the committed path and keeps
        it.  Referenced artifact paths are never touched.  A live lease is
        preserved unless the caller explicitly passes a newer token.

        ``after_snapshot`` is an optional test/coordination hook invoked after
        the reference snapshot is read and before anything is deleted.  Normal
        callers omit it.
        """
        folder = self.data_dir / run_id
        if not folder.exists():
            return
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                run = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
                if keep_token is None and run and run["status"] == "running" and self._lease_valid(run, _now()):
                    keep_token = run["lease_token"]
                rows = conn.execute("SELECT path FROM artifacts WHERE run_id=?", (run_id,)).fetchall()
                referenced = {Path(row["path"]).resolve() for row in rows if row["path"]}
                if after_snapshot is not None:
                    after_snapshot()

                staging = folder / ".staging"
                if staging.exists():
                    for entry in staging.iterdir():
                        if keep_token and entry.name == keep_token:
                            continue
                        try:
                            if entry.is_dir():
                                shutil.rmtree(entry, ignore_errors=True)
                            elif entry.is_file():
                                entry.unlink()
                        except OSError:
                            pass

                objects = folder / "objects"
                if objects.exists():
                    for entry in objects.iterdir():
                        if entry.is_file() and entry.resolve() not in referenced:
                            try:
                                entry.unlink()
                            except OSError:
                                pass

                for entry in folder.iterdir():
                    if entry.name in (".staging", "objects"):
                        continue
                    if entry.is_file() and entry.resolve() not in referenced:
                        try:
                            entry.unlink()
                        except OSError:
                            pass
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def get_checkpoints(self, run_id):
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM checkpoints WHERE run_id=? ORDER BY cursor", (run_id,)).fetchall()
        return [self._checkpoint_row(row) for row in rows]

    def save_checkpoint(self, run_id, cursor, state):
        payload = json.dumps(state, ensure_ascii=False, sort_keys=True)
        with self._conn() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO checkpoints (id, run_id, cursor, state, sha, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (uuid.uuid4().hex[:12], run_id, cursor, payload, domain.digest(state), _now()),
            )
        return next(c for c in self.get_checkpoints(run_id) if c["cursor"] == cursor)

    def add_artifact(self, task_id, run_id, step_index, name, path, size, sha256, lease_token=None, generation=0):
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT OR IGNORE INTO artifacts"
                " (id, run_id, task_id, step_index, name, path, bytes, sha256, created_at, lease_token, generation)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    uuid.uuid4().hex[:12],
                    run_id,
                    task_id,
                    step_index,
                    name,
                    str(path),
                    int(size),
                    sha256,
                    _now(),
                    lease_token,
                    int(generation),
                ),
            )
            row = conn.execute(
                "SELECT * FROM artifacts WHERE run_id=? AND step_index=? AND name=?", (run_id, step_index, name)
            ).fetchone()
            self._event(conn, f"产物已登记：{name}", task_id=task_id, run_id=run_id)
            conn.commit()
        return self._artifact_row(row)

    def refresh_artifact(self, artifact_id, path, size, sha256):
        with self._conn() as conn:
            conn.execute(
                "UPDATE artifacts SET path=?, bytes=?, sha256=? WHERE id=?",
                (str(path), int(size), sha256, artifact_id),
            )
        return self.get_artifact(artifact_id)

    def publish_generated_artifact(
        self,
        task_id,
        run_id,
        step_index,
        name,
        content,
        lease_token=None,
        generation=0,
    ):
        """Write one generated object and register it in the same transaction.

        The file is written to a unique object path while the SQLite write lock
        is held.  ``cleanup_run_storage`` takes the same lock around its
        reference snapshot and deletions, so it can neither miss this object
        after publication nor delete it before the row is visible.
        """
        if not name or name in (".", "..") or Path(name).name != name or "/" in name or "\\" in name:
            raise ValueError("产物名称无效")
        raw = content if isinstance(content, bytes) else str(content).encode("utf-8")
        target = None
        temp = None
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                run = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
                if not run or run["task_id"] != task_id:
                    raise ValueError("运行不存在或不属于当前任务")
                objects = self.data_dir / run_id / "objects"
                objects.mkdir(parents=True, exist_ok=True)
                target = objects / f"{int(step_index)}-{uuid.uuid4().hex[:12]}-{name}"
                temp = objects / f".tmp-{uuid.uuid4().hex}"
                temp.write_bytes(raw)
                os.replace(temp, target)
                digest = hashlib.sha256(raw).hexdigest()
                existing = conn.execute(
                    "SELECT * FROM artifacts WHERE run_id=? AND step_index=? AND name=?",
                    (run_id, int(step_index), name),
                ).fetchone()
                if existing:
                    conn.execute(
                        "UPDATE artifacts SET path=?, bytes=?, sha256=?, lease_token=?, generation=? WHERE id=?",
                        (str(target), len(raw), digest, lease_token, int(generation), existing["id"]),
                    )
                else:
                    conn.execute(
                        "INSERT INTO artifacts"
                        " (id, run_id, task_id, step_index, name, path, bytes, sha256, created_at, lease_token, generation)"
                        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            uuid.uuid4().hex[:12],
                            run_id,
                            task_id,
                            int(step_index),
                            name,
                            str(target),
                            len(raw),
                            digest,
                            _now(),
                            lease_token,
                            int(generation),
                        ),
                    )
                self._event(conn, f"产物已登记：{name}", task_id=task_id, run_id=run_id)
                conn.commit()
            except Exception:
                conn.rollback()
                for path in (temp, target):
                    if path is not None:
                        try:
                            if path.exists():
                                path.unlink()
                        except OSError:
                            pass
                raise
        return self.artifact_for_step(run_id, step_index, name)

    def get_artifact(self, artifact_id):
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM artifacts WHERE id=?", (artifact_id,)).fetchone()
        return self._artifact_row(row) if row else None

    def list_artifacts(self, task_id=None, run_id=None):
        with self._conn() as conn:
            if run_id:
                rows = conn.execute("SELECT * FROM artifacts WHERE run_id=? ORDER BY step_index, name", (run_id,)).fetchall()
            elif task_id:
                rows = conn.execute("SELECT * FROM artifacts WHERE task_id=? ORDER BY created_at, step_index", (task_id,)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM artifacts ORDER BY created_at DESC LIMIT 100").fetchall()
        return [self._artifact_row(row) for row in rows]

    def artifact_for_step(self, run_id, step_index, name):
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM artifacts WHERE run_id=? AND step_index=? AND name=?", (run_id, step_index, name)
            ).fetchone()
        return self._artifact_row(row) if row else None

    # ---------- events ----------

    def add_event(self, message, task_id=None, run_id=None, level="info"):
        with self._conn() as conn:
            self._event(conn, message, task_id=task_id, run_id=run_id, level=level)

    def _event(self, conn, message, task_id=None, run_id=None, level="info"):
        conn.execute(
            "INSERT INTO events (task_id, run_id, level, message, created_at) VALUES (?, ?, ?, ?, ?)",
            (task_id, run_id, level, str(message)[:1000], _now()),
        )

    def list_events(self, run_id=None, task_id=None, limit=100):
        with self._conn() as conn:
            if run_id:
                rows = conn.execute("SELECT * FROM events WHERE run_id=? ORDER BY id DESC LIMIT ?", (run_id, int(limit))).fetchall()
            elif task_id:
                rows = conn.execute("SELECT * FROM events WHERE task_id=? ORDER BY id DESC LIMIT ?", (task_id, int(limit))).fetchall()
            else:
                rows = conn.execute("SELECT * FROM events ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
        return [dict(row) for row in rows]

    # ---------- settings ----------

    def set_setting(self, key, value):
        with self._conn() as conn:
            conn.execute("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    def get_setting(self, key, default=None):
        with self._conn() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def all_settings(self):
        with self._conn() as conn:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
        return {row["key"]: row["value"] for row in rows}

    def delete_setting(self, key):
        with self._conn() as conn:
            conn.execute("DELETE FROM settings WHERE key=?", (key,))

    def save_ai_config(self, base_url, model, encrypted_key, key_fingerprint, clear=False):
        """Update model settings and bump the config generation atomically."""
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            current = int(self._setting(conn, "ai_config_version", "0") or 0)
            if clear:
                conn.execute("DELETE FROM settings WHERE key='ai_key'")
                self._set(conn, "ai_key_status", "unconfigured")
                self._set(conn, "ai_key_fingerprint", "")
            else:
                if base_url is not None:
                    self._set(conn, "ai_base_url", str(base_url))
                if model is not None:
                    self._set(conn, "ai_model", str(model))
                if encrypted_key is not None:
                    self._set(conn, "ai_key", str(encrypted_key))
                    self._set(conn, "ai_key_status", "saved")
                if key_fingerprint is not None:
                    self._set(conn, "ai_key_fingerprint", str(key_fingerprint or ""))
            self._set(conn, "ai_config_version", str(current + 1))
            conn.commit()
        return current + 1

    # ---------- AI receipts ----------

    def create_pending_ai(
        self,
        task_id,
        ai_run_id,
        capability,
        destination,
        scope,
        digest,
        config_version=0,
        key_fingerprint="",
        model="",
    ):
        with self._conn() as conn:
            pending_id = self._insert_pending_ai_tx(
                conn,
                task_id,
                ai_run_id,
                capability,
                destination,
                scope,
                digest,
                config_version=config_version,
                key_fingerprint=key_fingerprint,
                model=model,
            )
            conn.commit()
        return self.get_pending_ai(pending_id)

    def _insert_pending_ai_tx(
        self,
        conn,
        task_id,
        ai_run_id,
        capability,
        destination,
        scope,
        digest,
        config_version=0,
        key_fingerprint="",
        model="",
    ):
        pending_id = uuid.uuid4().hex[:12]
        messages_digest = domain.digest(scope.get("messages") or [])
        conn.execute(
            "INSERT INTO pending_ai"
            " (id, task_id, ai_run_id, capability, destination, scope, digest, status, created_at,"
            " config_version, key_fingerprint, model, messages_digest)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?)",
            (
                pending_id,
                task_id,
                ai_run_id,
                capability,
                destination,
                json.dumps(scope, ensure_ascii=False),
                digest,
                _now(),
                int(config_version),
                str(key_fingerprint or ""),
                str(model or ""),
                messages_digest,
            ),
        )
        return pending_id

    def start_plan_round(
        self,
        ai_id,
        task_id,
        capability,
        destination,
        scope,
        digest,
        config_version=0,
        key_fingerprint="",
        model="",
        request=None,
    ):
        """Atomically create one pending plan round and reopen its AI run.

        A prior round must have reached ``awaiting_next`` with no active attempt.
        Creating the receipt and moving to ``awaiting_confirmation`` happen in one
        write transaction, so a stale round can never leave an orphan receipt.
        """
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            ai = conn.execute("SELECT * FROM ai_runs WHERE id=?", (ai_id,)).fetchone()
            if not ai or ai["task_id"] != task_id or ai["capability"] != capability or capability != "plan":
                conn.rollback()
                raise ValueError("规划任务不存在或不属于当前任务")
            if ai["status"] != "awaiting_next" or ai["active_attempt_id"] is not None:
                conn.rollback()
                raise ValueError("当前规划没有待继续的模型轮次")
            pending_id = self._insert_pending_ai_tx(
                conn,
                task_id,
                ai_id,
                capability,
                destination,
                scope,
                digest,
                config_version=config_version,
                key_fingerprint=key_fingerprint,
                model=model,
            )
            changed = conn.execute(
                "UPDATE ai_runs SET status='awaiting_confirmation', request=?, config_version=?,"
                " key_fingerprint=?, active_attempt_id=NULL"
                " WHERE id=? AND status='awaiting_next' AND active_attempt_id IS NULL",
                (
                    json.dumps(request, ensure_ascii=False) if request is not None else None,
                    int(config_version),
                    str(key_fingerprint or ""),
                    ai_id,
                ),
            )
            if changed.rowcount != 1:
                conn.rollback()
                raise ValueError("规划轮次已变化，不能创建下一轮确认")
            conn.commit()
        return self.get_pending_ai(pending_id)

    def get_pending_ai(self, pending_id):
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM pending_ai WHERE id=?", (pending_id,)).fetchone()
        return self._pending_row(row) if row else None

    def list_pending_ai(self, task_id=None):
        with self._conn() as conn:
            if task_id:
                rows = conn.execute("SELECT * FROM pending_ai WHERE task_id=? ORDER BY created_at DESC", (task_id,)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM pending_ai ORDER BY created_at DESC").fetchall()
        return [self._pending_row(row) for row in rows]

    def cancel_pending_ai(self, pending_id):
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM pending_ai WHERE id=?", (pending_id,)).fetchone()
            if not row:
                conn.rollback()
                raise ValueError("确认请求不存在")
            if row["status"] != "pending":
                conn.rollback()
                raise ValueError("该确认已使用或已作废，不能取消")
            conn.execute("UPDATE pending_ai SET status='cancelled', used_at=? WHERE id=?", (_now(), pending_id))
            ai = conn.execute("SELECT status FROM ai_runs WHERE id=?", (row["ai_run_id"],)).fetchone()
            if ai and ai["status"] == "awaiting_confirmation":
                conn.execute(
                    "UPDATE ai_runs SET status='cancelled', active_attempt_id=NULL, finished_at=?"
                    " WHERE id=? AND status='awaiting_confirmation' AND active_attempt_id IS NULL",
                    (_now(), row["ai_run_id"]),
                )
            conn.commit()
        return self.get_pending_ai(pending_id)

    def invalidate_pending_ai(self, pending_id, error):
        """Invalidate only an untouched receipt and its still-pending AI run.

        A concurrent winner may already have consumed the receipt and moved the
        AI run to sending/completed/failed.  In that case this is a no-op: a
        losing click must never rewrite the winner's result or trace.
        """
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM pending_ai WHERE id=?", (pending_id,)).fetchone()
            if not row:
                conn.rollback()
                return None
            if row["status"] != "pending":
                conn.rollback()
                return self.get_ai_run(row["ai_run_id"] or "")
            ai = conn.execute("SELECT * FROM ai_runs WHERE id=?", (row["ai_run_id"],)).fetchone()
            if not ai or ai["status"] != "awaiting_confirmation":
                conn.rollback()
                return self._ai_row(ai) if ai else None
            now = _now()
            changed = conn.execute(
                "UPDATE pending_ai SET status='invalidated', used_at=? WHERE id=? AND status='pending'",
                (now, pending_id),
            )
            if changed.rowcount != 1:
                conn.rollback()
                return self.get_ai_run(row["ai_run_id"] or "")
            conn.execute(
                "UPDATE ai_runs SET status='invalidated', active_attempt_id=NULL, response=?, finished_at=?"
                " WHERE id=? AND status='awaiting_confirmation' AND active_attempt_id IS NULL",
                (json.dumps({"error": str(error)[:700]}, ensure_ascii=False), now, row["ai_run_id"]),
            )
            conn.commit()
        return self.get_ai_run(row["ai_run_id"] or "")

    def consume_pending_ai(
        self,
        pending_id,
        expected_config_version=None,
        expected_key_fingerprint=None,
        expected_destination=None,
        expected_model=None,
        expected_scope_digest=None,
        daily_limit=None,
    ):
        """Atomically validate configuration, consume the receipt and reserve a budget slot."""
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM pending_ai WHERE id=?", (pending_id,)).fetchone()
            if not row:
                conn.rollback()
                raise ValueError("确认请求不存在")
            if row["status"] != "pending":
                conn.rollback()
                raise ValueError("该确认已使用或已作废，不能重复发送")
            try:
                scope = json.loads(row["scope"])
            except (TypeError, ValueError):
                conn.rollback()
                raise ValueError("确认范围已损坏，不能发送") from None
            actual_digest = domain.digest(scope)
            if actual_digest != row["digest"] or (row["messages_digest"] and domain.digest(scope.get("messages") or []) != row["messages_digest"]):
                conn.rollback()
                raise ValueError("确认范围摘要不一致，消息可能被篡改")
            if expected_scope_digest and expected_scope_digest != actual_digest:
                conn.rollback()
                raise ValueError("确认范围已变化，请重新预览")
            current_version = int(self._setting(conn, "ai_config_version", "0") or 0)
            current_fingerprint = self._setting(conn, "ai_key_fingerprint", "") or ""
            current_base = self._setting(conn, "ai_base_url", "") or ""
            current_model = self._setting(conn, "ai_model", "") or ""
            current_key = self._setting(conn, "ai_key", "") or ""
            if not current_key:
                conn.rollback()
                raise ValueError("API Key 已删除，不能发送")
            if (
                current_version != int(row["config_version"])
                or current_fingerprint != (row["key_fingerprint"] or "")
                or current_base != (row["destination"] or "")
                or current_model != (row["model"] or "")
                or (expected_config_version is not None and int(expected_config_version) != current_version)
                or (expected_key_fingerprint is not None and expected_key_fingerprint != current_fingerprint)
                or (expected_destination is not None and expected_destination != current_base)
                or (expected_model is not None and expected_model != current_model)
            ):
                conn.rollback()
                raise ValueError("模型配置在预览后已变化，请重新生成发送范围")
            if scope.get("destination") != row["destination"] or scope.get("model") != row["model"]:
                conn.rollback()
                raise ValueError("确认范围的目的地或模型不一致")
            ai = conn.execute("SELECT * FROM ai_runs WHERE id=?", (row["ai_run_id"],)).fetchone()
            if not ai or ai["status"] != "awaiting_confirmation":
                conn.rollback()
                raise ValueError("该 AI 任务当前不可确认")
            if ai["active_attempt_id"]:
                conn.rollback()
                raise ValueError("该 AI 任务已有发送中的请求")
            if int(ai["config_version"] or 0) != current_version or (ai["key_fingerprint"] or "") != current_fingerprint:
                conn.rollback()
                raise ValueError("AI 任务配置代际已变化，不能发送")
            limit = int(daily_limit if daily_limit is not None else self._setting(conn, "ai_daily_limit", str(domain.MAX_AI_ATTEMPTS_PER_DAY)))
            day = _today_utc()
            used = conn.execute("SELECT COUNT(*) AS c FROM ai_attempts WHERE day_utc=?", (day,)).fetchone()["c"]
            if int(used) >= limit:
                conn.rollback()
                raise ValueError(f"今日模型请求预算已用完（{used}/{limit}），未发送")
            attempt_id = uuid.uuid4().hex[:12]
            conn.execute(
                "INSERT INTO ai_attempts"
                " (id, task_id, ai_run_id, pending_id, day_utc, destination, model, key_fingerprint, status, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'started', ?)",
                (
                    attempt_id,
                    row["task_id"],
                    row["ai_run_id"],
                    pending_id,
                    day,
                    current_base,
                    current_model,
                    current_fingerprint,
                    _now(),
                ),
            )
            conn.execute("UPDATE pending_ai SET status='used', used_at=? WHERE id=?", (_now(), pending_id))
            changed = conn.execute(
                "UPDATE ai_runs SET status='sending', active_attempt_id=?"
                " WHERE id=? AND status='awaiting_confirmation' AND active_attempt_id IS NULL",
                (attempt_id, row["ai_run_id"]),
            )
            if changed.rowcount != 1:
                conn.rollback()
                raise ValueError("AI 任务状态已变化，不能发送")
            conn.commit()
        return {
            "pending": self.get_pending_ai(pending_id),
            "ai": self.get_ai_run(row["ai_run_id"]),
            "attempt": self.get_ai_attempt(attempt_id),
            "config": {
                "base_url": current_base,
                "model": current_model,
                "encrypted_key": current_key,
                "key_fingerprint": current_fingerprint,
                "config_version": current_version,
            },
        }

    def count_ai_attempts(self, day_utc=None):
        day = day_utc or _today_utc()
        with self._conn() as conn:
            row = conn.execute("SELECT COUNT(*) AS c FROM ai_attempts WHERE day_utc=?", (day,)).fetchone()
        return int(row["c"])

    def get_ai_attempt(self, attempt_id):
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM ai_attempts WHERE id=?", (attempt_id,)).fetchone()
        return dict(row) if row else None

    def update_ai_attempt(self, attempt_id, status, error=None, expected_status="started", require_active=True):
        """Finalize one attempt only while it is the AI run's active generation."""
        where = "id=? AND status=?"
        values = [status, _now(), str(error)[:700] if error else None, attempt_id, expected_status]
        if require_active:
            where += (
                " AND EXISTS (SELECT 1 FROM ai_runs r"
                " WHERE r.id=ai_attempts.ai_run_id AND r.status='sending'"
                " AND r.active_attempt_id=ai_attempts.id)"
            )
        with self._conn() as conn:
            conn.execute(f"UPDATE ai_attempts SET status=?, finished_at=?, error=? WHERE {where}", values)
        return self.get_ai_attempt(attempt_id)

    def create_ai_run(
        self,
        task_id,
        run_id,
        capability,
        status,
        mode,
        destination=None,
        request=None,
        trace=None,
        response=None,
        config_version=0,
        key_fingerprint="",
    ):
        ai_id = uuid.uuid4().hex[:12]
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO ai_runs"
                " (id, task_id, run_id, capability, status, mode, destination, request, response, trace,"
                " created_at, config_version, key_fingerprint)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    ai_id,
                    task_id,
                    run_id,
                    capability,
                    status,
                    mode,
                    destination,
                    json.dumps(request, ensure_ascii=False) if request is not None else None,
                    json.dumps(response, ensure_ascii=False) if response is not None else None,
                    json.dumps(trace, ensure_ascii=False) if trace is not None else None,
                    _now(),
                    int(config_version),
                    str(key_fingerprint or ""),
                ),
            )
        return self.get_ai_run(ai_id)

    def update_ai_run(self, ai_id, expected_status=None, expected_attempt_id=None, **fields):
        allowed = {
            "status",
            "response",
            "trace",
            "finished_at",
            "request",
            "mode",
            "destination",
            "config_version",
            "key_fingerprint",
        }
        values = []
        clauses = []
        for key, value in fields.items():
            if key not in allowed:
                continue
            if key in ("response", "trace", "request"):
                value = json.dumps(value, ensure_ascii=False) if value is not None else None
            clauses.append(f"{key}=?")
            values.append(value)
        if "status" in fields and fields["status"] in (
            "completed",
            "failed",
            "awaiting_next",
            "invalidated",
            "cancelled",
        ):
            clauses.append("active_attempt_id=NULL")
        if not clauses:
            return self.get_ai_run(ai_id)
        where = "id=?"
        values.append(ai_id)
        if expected_status is not None:
            where += " AND status=?"
            values.append(expected_status)
        if expected_attempt_id is not None:
            # The attempt must be the current active generation, not merely a
            # historical attempt belonging to the same AI run.
            where += " AND active_attempt_id=?"
            values.append(expected_attempt_id)
        with self._conn() as conn:
            conn.execute(f"UPDATE ai_runs SET {', '.join(clauses)} WHERE {where}", values)
        return self.get_ai_run(ai_id)

    def get_ai_run(self, ai_id):
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM ai_runs WHERE id=?", (ai_id,)).fetchone()
        return self._ai_row(row) if row else None

    def list_ai_runs(self, task_id=None, limit=20):
        with self._conn() as conn:
            if task_id:
                rows = conn.execute("SELECT * FROM ai_runs WHERE task_id=? ORDER BY created_at DESC, rowid DESC LIMIT ?", (task_id, int(limit))).fetchall()
            else:
                rows = conn.execute("SELECT * FROM ai_runs ORDER BY created_at DESC, rowid DESC LIMIT ?", (int(limit),)).fetchall()
        return [self._ai_row(row) for row in rows]

    # ---------- row mapping ----------

    @staticmethod
    def _task_row(row):
        data = dict(row)
        return {
            "id": data["id"],
            "name": data["name"],
            "steps": json.loads(data["steps"]),
            "checkpoint_every": data["checkpoint_every"],
            "status": data["status"],
            "latest_run_id": data["latest_run_id"],
            "created_at": data["created_at"],
            "updated_at": data["updated_at"],
            "artifact_count": data.get("artifact_count", 0),
            "run_count": data.get("run_count", 0),
        }

    @staticmethod
    def _run_row(row):
        data = dict(row)
        data["task_name"] = data.get("task_name")
        return data

    @staticmethod
    def _step_row(row):
        data = dict(row)
        if data.get("output"):
            try:
                data["output"] = json.loads(data["output"])
            except ValueError:
                pass
        return data

    @staticmethod
    def _checkpoint_row(row):
        data = dict(row)
        try:
            data["state"] = json.loads(data["state"])
        except ValueError:
            pass
        return data

    @staticmethod
    def _artifact_row(row):
        return dict(row)

    @staticmethod
    def _pending_row(row):
        data = dict(row)
        try:
            data["scope"] = json.loads(data["scope"])
        except ValueError:
            pass
        return data

    @staticmethod
    def _ai_row(row):
        data = dict(row)
        for key in ("request", "response", "trace"):
            if data.get(key):
                try:
                    data[key] = json.loads(data[key])
                except ValueError:
                    pass
        return data
