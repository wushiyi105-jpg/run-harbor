import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app.adapters.sqlite_store import Store
from app.engine import Engine


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "app.db"
        self.store = Store(self.db, Path(self.tmp.name) / "artifacts")

    def tearDown(self):
        self.tmp.cleanup()

    def test_migration_keeps_legacy_records_and_reaches_latest(self):
        legacy = Path(self.tmp.name) / "legacy.db"
        with sqlite3.connect(legacy) as conn:
            conn.execute("CREATE TABLE records (id TEXT PRIMARY KEY, kind TEXT, payload TEXT, result TEXT, created_at TEXT)")
            conn.execute("INSERT INTO records VALUES ('old', 'durable_run', '{}', '{}', '2026-01-01')")
        store = Store(legacy, Path(self.tmp.name) / "legacy-artifacts")
        self.assertEqual(store.schema_version(), 2)
        with sqlite3.connect(legacy) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM records").fetchone()[0], 1)
            columns = {row[1] for row in conn.execute("PRAGMA table_info(runs)")}
        self.assertTrue({"lease_until", "heartbeat_at", "previous_run_id"}.issubset(columns))

    def test_task_run_completion_and_checkpoints(self):
        task = self.store.create_task("周报", ["拉取数据", "生成摘要", "导出报告"], 1)
        run = self.store.create_run(task["id"])
        engine = Engine(self.store)
        finished = engine.advance_to_end(run["id"])
        self.assertEqual(finished["status"], "completed")
        self.assertEqual(finished["cursor"], 3)
        self.assertEqual(len(self.store.get_steps(run["id"])), 3)
        self.assertEqual(len(self.store.get_checkpoints(run["id"])), 2)
        self.assertEqual(len(self.store.list_artifacts(run_id=run["id"])), 4)
        self.assertEqual(self.store.get_task(task["id"])["status"], "completed")

    def test_claim_is_exclusive(self):
        task = self.store.create_task("t", ["a"], 1)
        run = self.store.create_run(task["id"])

        def claim():
            try:
                self.store.claim_run(run["id"], lease_seconds=60)
                return True
            except ValueError:
                return False

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: claim(), range(2)))
        self.assertEqual(results.count(True), 1)
        self.assertEqual(results.count(False), 1)

    def test_cancel_blocks_further_advance_and_retry_keeps_attempts(self):
        task = self.store.create_task("t", ["生成摘要"], 1)
        run = self.store.create_run(task["id"])
        engine = Engine(self.store)
        with self.assertRaises(ValueError):
            engine.advance(run["id"])
        failed = self.store.get_run(run["id"])
        self.assertEqual(failed["status"], "failed")
        retried = self.store.retry_run(run["id"])
        self.assertEqual(retried["status"], "queued")
        self.assertEqual(retried["attempt"], 2)
        self.store.cancel_run(run["id"])
        self.assertEqual(self.store.get_run(run["id"])["status"], "cancelled")
        with self.assertRaises(ValueError):
            engine.advance(run["id"])

    def test_interrupt_and_resume_uses_checkpoint(self):
        task = self.store.create_task("周报", ["拉取数据", "生成摘要", "导出报告"], 1)
        run = self.store.create_run(task["id"])
        engine = Engine(self.store)
        engine.advance(run["id"])
        engine.advance(run["id"])
        with sqlite3.connect(self.db) as conn:
            conn.execute("UPDATE runs SET status='running', lease_until='2000-01-01T00:00:00+00:00' WHERE id=?", (run["id"],))
            conn.execute("UPDATE run_steps SET status='running' WHERE run_id=? AND idx=2", (run["id"],))
        self.assertEqual(self.store.interrupt_stale(), 1)
        self.assertEqual(self.store.get_run(run["id"])["status"], "interrupted")
        resumed = self.store.resume_run(run["id"])
        self.assertEqual(resumed["status"], "queued")
        self.assertEqual(resumed["cursor"], 2)
        self.assertEqual(self.store.get_steps(run["id"])[2]["status"], "pending")

    def test_artifact_insert_is_idempotent(self):
        task = self.store.create_task("t", ["拉取数据"], 1)
        run = self.store.create_run(task["id"])
        path = Path(self.tmp.name) / "a.json"
        path.write_text("{}", encoding="utf-8")
        first = self.store.add_artifact(task["id"], run["id"], 0, "a.json", path, 2, "abc")
        second = self.store.add_artifact(task["id"], run["id"], 0, "a.json", path, 2, "abc")
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(len(self.store.list_artifacts(task_id=task["id"])), 1)

    def test_pending_ai_is_single_use(self):
        pending = self.store.create_pending_ai("t", None, "judge", "https://example.test/v1", {"messages": []}, "digest")
        used = self.store.consume_pending_ai(pending["id"])
        self.assertEqual(used["status"], "pending")
        with self.assertRaises(ValueError):
            self.store.consume_pending_ai(pending["id"])


if __name__ == "__main__":
    unittest.main()
