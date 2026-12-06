"""SQLite adapter for tasks, runs, checkpoints, artifacts and AI receipts."""

from __future__ import annotations

import json
import os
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
        conn.execute("PRAGMA journal_mode = WAL")
        return conn

    def _init(self):
        with self._conn() as conn:
            migrate(conn)

    def schema_version(self) -> int:
        with self._conn() as conn:
            row = conn.execute("SELECT MAX(version) AS v FROM schema_migrations").fetchone()
        return int(row["v"] or 0) if row else 0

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
        now = _now()
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            if not row:
                conn.rollback()
                raise ValueError("运行不存在")
            status = row["status"]
            lease = row["lease_until"]
            if status == "running" and lease and lease > now:
                conn.rollback()
                raise ValueError("运行已被另一个执行者领取")
            if status not in ("queued", "running"):
                conn.rollback()
                raise ValueError(f"当前状态不能推进：{domain.status_label(status)}")
            conn.execute(
                "UPDATE runs SET status='running', lease_until=?, heartbeat_at=?,"
                " started_at=COALESCE(started_at, ?), finished_at=NULL WHERE id=?",
                (_plus(lease_seconds), now, now, run_id),
            )
            conn.execute(
                "UPDATE tasks SET status='running', updated_at=? WHERE id=?",
                (now, row["task_id"]),
            )
            conn.commit()
        self.add_event("执行者已领取运行", task_id=row["task_id"], run_id=run_id)
        return self.get_run(run_id)

    def start_step(self, run_id, idx):
        now = _now()
        with self._conn() as conn:
            step = conn.execute("SELECT * FROM run_steps WHERE run_id=? AND idx=?", (run_id, idx)).fetchone()
            if not step:
                raise ValueError("步骤不存在")
            if step["status"] == "done":
                return self._step_row(step)
            conn.execute(
                "UPDATE run_steps SET status='running', started_at=?, finished_at=NULL, error=NULL"
                " WHERE run_id=? AND idx=?",
                (now, run_id, idx),
            )
            self._event(conn, f"开始步骤 {idx + 1}：{step['name']}", task_id=None, run_id=run_id)
        return next(s for s in self.get_steps(run_id) if s["idx"] == idx)

    def finish_step(self, run_id, idx, cursor, checkpoint_every, output, checkpoint_state):
        now = _now()
        run = self.get_run(run_id)
        if not run:
            raise ValueError("运行不存在")
        steps = self.get_steps(run_id)
        total = len(steps)
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            finished = cursor >= total
            changed = conn.execute(
                "UPDATE runs SET cursor=?, status=?, lease_until=NULL, heartbeat_at=?, finished_at=?, last_error=NULL"
                " WHERE id=? AND status='running'",
                (cursor, "completed" if finished else "running", now, now if finished else None, run_id),
            )
            if changed.rowcount != 1:
                conn.rollback()
                raise ValueError("运行已被取消或不在执行中，不能写入完成步骤")
            step_changed = conn.execute(
                "UPDATE run_steps SET status='done', output=?, finished_at=? WHERE run_id=? AND idx=? AND status='running'",
                (json.dumps(output, ensure_ascii=False), now, run_id, idx),
            )
            if step_changed.rowcount != 1:
                existing_step = conn.execute("SELECT status FROM run_steps WHERE run_id=? AND idx=?", (run_id, idx)).fetchone()
                if not existing_step or existing_step["status"] != "done":
                    conn.rollback()
                    raise ValueError("步骤不在执行中，不能写入完成状态")
            if not finished and cursor > 0 and cursor % max(1, int(checkpoint_every)) == 0:
                state = json.loads(json.dumps(checkpoint_state, ensure_ascii=False))
                for entry in state.get("steps", []):
                    if int(entry.get("idx", -1)) < cursor:
                        entry["status"] = "done"
                payload = json.dumps(state, ensure_ascii=False, sort_keys=True)
                conn.execute(
                    "INSERT OR IGNORE INTO checkpoints (id, run_id, cursor, state, sha, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (uuid.uuid4().hex[:12], run_id, cursor, payload, domain.digest(state), now),
                )
                self._event(conn, f"已保存检查点：步骤 {cursor}", run_id=run_id)
            self._event(
                conn,
                "运行完成" if finished else f"步骤 {idx + 1} 完成",
                task_id=run["task_id"],
                run_id=run_id,
            )
            conn.execute(
                "UPDATE tasks SET status=?, updated_at=? WHERE id=?",
                ("completed" if finished else "running", now, run["task_id"]),
            )
            conn.commit()
        return self.get_run(run_id)

    def fail_step(self, run_id, idx, message):
        now = _now()
        run = self.get_run(run_id)
        if not run:
            raise ValueError("运行不存在")
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            changed = conn.execute(
                "UPDATE runs SET status='failed', last_error=?, lease_until=NULL, heartbeat_at=?, finished_at=? WHERE id=? AND status='running'",
                (str(message)[:1000], now, now, run_id),
            )
            if changed.rowcount != 1:
                # The run was cancelled or otherwise closed while the step was
                # executing; do not overwrite that newer terminal state.
                conn.rollback()
                return self.get_run(run_id)
            conn.execute(
                "UPDATE run_steps SET status='failed', error=?, finished_at=? WHERE run_id=? AND idx=? AND status='running'",
                (str(message)[:1000], now, run_id, idx),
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
                    "UPDATE runs SET status='interrupted', lease_until=NULL, last_error=? WHERE id=?",
                    ("执行进程在步骤完成前退出，等待从检查点恢复", row["id"]),
                )
                conn.execute(
                    "UPDATE run_steps SET status='pending' WHERE run_id=? AND status='running'", (row["id"],)
                )
                conn.execute(
                    "UPDATE tasks SET status='interrupted', updated_at=? WHERE id=?", (now, row["task_id"])
                )
                self._event(conn, "检测到中断的运行", task_id=row["task_id"], run_id=row["id"], level="warn")
            conn.commit()
        return len(rows)

    def cancel_run(self, run_id):
        now = _now()
        run = self.get_run(run_id)
        if not run:
            raise ValueError("运行不存在")
        if run["status"] in ("completed", "cancelled"):
            raise ValueError("已完成或已取消的运行不能再次取消")
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            changed = conn.execute(
                "UPDATE runs SET status='cancelled', lease_until=NULL, finished_at=? WHERE id=? AND status NOT IN ('completed','cancelled')",
                (now, run_id),
            )
            if changed.rowcount != 1:
                conn.rollback()
                raise ValueError("运行状态已改变，不能取消")
            conn.execute(
                "UPDATE run_steps SET status='cancelled' WHERE run_id=? AND status IN ('pending','running')", (run_id,)
            )
            conn.execute("UPDATE tasks SET status='cancelled', updated_at=? WHERE id=?", (now, run["task_id"]))
            self._event(conn, "运行已取消；未发送的步骤不会继续", task_id=run["task_id"], run_id=run_id, level="warn")
            conn.commit()
        return self.get_run(run_id)

    def retry_run(self, run_id):
        now = _now()
        run = self.get_run(run_id)
        if not run:
            raise ValueError("运行不存在")
        if run["status"] not in ("failed", "interrupted"):
            raise ValueError("只有失败或中断的运行可以重试")
        if int(run["attempt"]) >= int(run["max_attempts"]):
            raise ValueError("已达到最大重试次数")
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "UPDATE run_steps SET status='pending', error=NULL, started_at=NULL, finished_at=NULL"
                " WHERE run_id=? AND status IN ('failed','running')",
                (run_id,),
            )
            conn.execute(
                "UPDATE runs SET status='queued', attempt=attempt+1, lease_until=NULL, last_error=NULL, finished_at=NULL WHERE id=?",
                (run_id,),
            )
            conn.execute("UPDATE tasks SET status='queued', updated_at=? WHERE id=?", (now, run["task_id"]))
            self._event(
                conn,
                f"第 {int(run['attempt']) + 1} 次尝试已排队",
                task_id=run["task_id"],
                run_id=run_id,
            )
            conn.commit()
        return self.get_run(run_id)

    def resume_run(self, run_id):
        now = _now()
        run = self.get_run(run_id)
        if not run:
            raise ValueError("运行不存在")
        if run["status"] != "interrupted":
            raise ValueError("只有中断的运行可以恢复")
        checkpoints = self.get_checkpoints(run_id)
        cursor = checkpoints[-1]["cursor"] if checkpoints else 0
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("UPDATE run_steps SET status='pending', error=NULL WHERE run_id=? AND idx>=?", (run_id, cursor))
            conn.execute(
                "UPDATE runs SET status='queued', cursor=?, lease_until=NULL, last_error=NULL, finished_at=NULL WHERE id=?",
                (cursor, run_id),
            )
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

    def add_artifact(self, task_id, run_id, step_index, name, path, size, sha256):
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT OR IGNORE INTO artifacts (id, run_id, task_id, step_index, name, path, bytes, sha256, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (uuid.uuid4().hex[:12], run_id, task_id, step_index, name, str(path), int(size), sha256, _now()),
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

    # ---------- AI receipts ----------

    def create_pending_ai(self, task_id, ai_run_id, capability, destination, scope, digest):
        pending_id = uuid.uuid4().hex[:12]
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO pending_ai (id, task_id, ai_run_id, capability, destination, scope, digest, status, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?)",
                (pending_id, task_id, ai_run_id, capability, destination, json.dumps(scope, ensure_ascii=False), digest, _now()),
            )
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

    def consume_pending_ai(self, pending_id):
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM pending_ai WHERE id=?", (pending_id,)).fetchone()
            if not row:
                conn.rollback()
                raise ValueError("确认请求不存在")
            if row["status"] != "pending":
                conn.rollback()
                raise ValueError("该确认已使用或已作废，不能重复发送")
            conn.execute("UPDATE pending_ai SET status='used', used_at=? WHERE id=?", (_now(), pending_id))
            conn.commit()
        return self._pending_row(row)

    def create_ai_run(self, task_id, run_id, capability, status, mode, destination=None, request=None, trace=None, response=None):
        ai_id = uuid.uuid4().hex[:12]
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO ai_runs (id, task_id, run_id, capability, status, mode, destination, request, response, trace, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
                ),
            )
        return self.get_ai_run(ai_id)

    def update_ai_run(self, ai_id, **fields):
        allowed = {"status", "response", "trace", "finished_at", "request", "mode", "destination"}
        values = []
        clauses = []
        for key, value in fields.items():
            if key not in allowed:
                continue
            if key in ("response", "trace", "request"):
                value = json.dumps(value, ensure_ascii=False) if value is not None else None
            clauses.append(f"{key}=?")
            values.append(value)
        if not clauses:
            return self.get_ai_run(ai_id)
        values.append(ai_id)
        with self._conn() as conn:
            conn.execute(f"UPDATE ai_runs SET {', '.join(clauses)} WHERE id=?", values)
        return self.get_ai_run(ai_id)

    def get_ai_run(self, ai_id):
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM ai_runs WHERE id=?", (ai_id,)).fetchone()
        return self._ai_row(row) if row else None

    def list_ai_runs(self, task_id=None, limit=20):
        with self._conn() as conn:
            if task_id:
                rows = conn.execute("SELECT * FROM ai_runs WHERE task_id=? ORDER BY created_at DESC LIMIT ?", (task_id, int(limit))).fetchall()
            else:
                rows = conn.execute("SELECT * FROM ai_runs ORDER BY created_at DESC LIMIT ?", (int(limit),)).fetchall()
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
