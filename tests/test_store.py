import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app import domain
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
        self.assertEqual(store.schema_version(), 4)
        with sqlite3.connect(legacy) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM records").fetchone()[0], 1)
            run_columns = {row[1] for row in conn.execute("PRAGMA table_info(runs)")}
            pending_columns = {row[1] for row in conn.execute("PRAGMA table_info(pending_ai)")}
            ai_columns = {row[1] for row in conn.execute("PRAGMA table_info(ai_runs)")}
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertTrue({"lease_until", "heartbeat_at", "previous_run_id", "lease_token", "generation"}.issubset(run_columns))
        self.assertTrue({"config_version", "key_fingerprint", "model", "messages_digest"}.issubset(pending_columns))
        self.assertIn("active_attempt_id", ai_columns)
        self.assertIn("ai_attempts", tables)

    def test_task_run_completion_and_checkpoints(self):
        task = self.store.create_task("周报", ["拉取数据", "生成摘要", "导出报告"], 1)
        run = self.store.create_run(task["id"])
        engine = Engine(self.store)
        finished = engine.advance_to_end(run["id"])
        self.assertEqual(finished["status"], "awaiting_model")
        self.assertEqual(finished["cursor"], 3)
        self.assertEqual(len(self.store.get_steps(run["id"])), 3)
        self.assertEqual(len(self.store.get_checkpoints(run["id"])), 2)
        self.assertEqual(len(self.store.list_artifacts(run_id=run["id"])), 4)
        self.assertEqual(self.store.get_task(task["id"])["status"], "awaiting_model")
        self.assertFalse(self.store.has_model_publication(run["id"]))

    def test_losing_confirmation_cannot_invalidate_running_or_completed_ai(self):
        task = self.store.create_task("t", ["a"], 1)
        run = self.store.create_run(task["id"])
        self.store.set_setting("ai_base_url", "http://model.invalid/v1")
        self.store.set_setting("ai_model", "demo")
        self.store.set_setting("ai_key", "enc:demo")
        self.store.set_setting("ai_key_fingerprint", "fingerprint")
        self.store.set_setting("ai_config_version", "1")
        ai = self.store.create_ai_run(
            task["id"],
            run["id"],
            "judge",
            "awaiting_confirmation",
            "external",
            destination="http://model.invalid/v1",
            config_version=1,
            key_fingerprint="fingerprint",
        )
        scope = {
            "destination": "http://model.invalid/v1",
            "model": "demo",
            "config_version": 1,
            "key_fingerprint": "fingerprint",
            "messages": [{"role": "user", "content": "hi"}],
        }
        pending = self.store.create_pending_ai(
            task["id"],
            ai["id"],
            "judge",
            scope["destination"],
            scope,
            domain.digest(scope),
            config_version=1,
            key_fingerprint="fingerprint",
            model="demo",
        )
        consumed = self.store.consume_pending_ai(pending["id"])
        self.assertEqual(consumed["ai"]["status"], "sending")
        losing = self.store.invalidate_pending_ai(pending["id"], "loser")
        self.assertEqual(losing["status"], "sending")
        self.assertIsNone(losing["response"])

        attempt = consumed["attempt"]
        self.store.update_ai_attempt(attempt["id"], "success")
        completed = self.store.update_ai_run(
            ai["id"],
            expected_status="sending",
            expected_attempt_id=attempt["id"],
            status="completed",
            response={"ok": True},
        )
        self.assertEqual(completed["status"], "completed")
        late_failure = self.store.update_ai_run(
            ai["id"],
            expected_status="sending",
            expected_attempt_id=attempt["id"],
            status="failed",
            response={"error": "late"},
        )
        self.assertEqual(late_failure["status"], "completed")
        self.assertEqual(late_failure["response"], {"ok": True})
        self.store.invalidate_pending_ai(pending["id"], "late loser")
        self.assertEqual(self.store.get_ai_run(ai["id"])["status"], "completed")
        self.assertEqual(self.store.get_pending_ai(pending["id"])["status"], "used")

        self.store.update_ai_attempt(attempt["id"], "failed", "late")
        self.assertEqual(self.store.get_ai_attempt(attempt["id"])["status"], "success")
        self.assertEqual(self.store.count_ai_attempts(), 1)

    def test_old_attempt_cannot_overwrite_next_plan_round(self):
        task = self.store.create_task("t", ["a"], 1)
        run = self.store.create_run(task["id"])
        self.store.set_setting("ai_base_url", "http://model.invalid/v1")
        self.store.set_setting("ai_model", "demo")
        self.store.set_setting("ai_key", "enc:demo")
        self.store.set_setting("ai_key_fingerprint", "fingerprint")
        self.store.set_setting("ai_config_version", "1")
        ai = self.store.create_ai_run(
            task["id"],
            run["id"],
            "plan",
            "awaiting_confirmation",
            "external",
            destination="http://model.invalid/v1",
            request={"messages": [], "model": "demo"},
            trace=[],
            config_version=1,
            key_fingerprint="fingerprint",
        )
        scope = {
            "destination": "http://model.invalid/v1",
            "model": "demo",
            "config_version": 1,
            "key_fingerprint": "fingerprint",
            "messages": [{"role": "user", "content": "round 1"}],
        }
        pending1 = self.store.create_pending_ai(
            task["id"], ai["id"], "plan", scope["destination"], scope, domain.digest(scope),
            config_version=1, key_fingerprint="fingerprint", model="demo",
        )
        attempt1 = self.store.consume_pending_ai(pending1["id"])["attempt"]
        self.store.update_ai_attempt(attempt1["id"], "success")
        waiting = self.store.update_ai_run(
            ai["id"],
            expected_status="sending",
            expected_attempt_id=attempt1["id"],
            status="awaiting_next",
            trace=[{"round": 1, "action": "tool"}],
            response={"next": "confirm_next"},
        )
        self.assertEqual(waiting["status"], "awaiting_next")
        self.assertIsNone(waiting["active_attempt_id"])

        next_scope = dict(scope)
        next_scope["messages"] = [{"role": "user", "content": "round 2"}]
        pending2 = self.store.start_plan_round(
            ai["id"],
            task["id"],
            "plan",
            next_scope["destination"],
            next_scope,
            domain.digest(next_scope),
            config_version=1,
            key_fingerprint="fingerprint",
            model="demo",
            request={"messages": next_scope["messages"], "model": "demo"},
        )
        attempt2 = self.store.consume_pending_ai(pending2["id"])["attempt"]
        sending = self.store.get_ai_run(ai["id"])
        self.assertEqual(sending["status"], "sending")
        self.assertEqual(sending["active_attempt_id"], attempt2["id"])

        self.store.update_ai_attempt(attempt1["id"], "failed", "late")
        self.assertEqual(self.store.get_ai_attempt(attempt1["id"])["status"], "success")
        late = self.store.update_ai_run(
            ai["id"],
            expected_status="sending",
            expected_attempt_id=attempt1["id"],
            status="completed",
            response={"late": True},
            trace=[{"round": 99}],
        )
        self.assertEqual(late["status"], "sending")
        self.assertEqual(late["active_attempt_id"], attempt2["id"])
        self.assertEqual(late["trace"], [{"round": 1, "action": "tool"}])
        self.assertEqual(late["response"], {"next": "confirm_next"})

        self.store.update_ai_attempt(attempt2["id"], "success")
        done = self.store.update_ai_run(
            ai["id"],
            expected_status="sending",
            expected_attempt_id=attempt2["id"],
            status="completed",
            response={"round": 2},
        )
        self.assertEqual(done["status"], "completed")
        self.assertIsNone(done["active_attempt_id"])
        late_again = self.store.update_ai_run(
            ai["id"],
            expected_status="sending",
            expected_attempt_id=attempt1["id"],
            status="failed",
            response={"late": True},
        )
        self.assertEqual(late_again["status"], "completed")
        self.assertEqual(late_again["response"], {"round": 2})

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

    def test_old_generation_cannot_start_or_finish_after_reclaim(self):
        task = self.store.create_task("t", ["a"], 1)
        run = self.store.create_run(task["id"])
        first = self.store.claim_run(run["id"], lease_seconds=60)
        token1 = first["lease_token"]
        self.store.start_step(run["id"], 0, token1)
        with sqlite3.connect(self.db) as conn:
            conn.execute("UPDATE runs SET lease_until='2000-01-01T00:00:00+00:00' WHERE id=?", (run["id"],))
        second = self.store.claim_run(run["id"], lease_seconds=60)
        token2 = second["lease_token"]
        self.assertNotEqual(token1, token2)
        with self.assertRaises(ValueError):
            self.store.start_step(run["id"], 0, token1)
        with self.assertRaises(ValueError):
            self.store.finish_step(run["id"], 0, token1, 1, 1, {"artifacts": []}, [])
        late_fail = self.store.fail_step(run["id"], 0, token1, "迟到的失败")
        self.assertEqual(late_fail["status"], "running")
        self.store.start_step(run["id"], 0, token2)
        finished = self.store.finish_step(run["id"], 0, token2, 1, 1, {"artifacts": []}, [])
        self.assertEqual(finished["status"], "completed")

    def test_cancel_prevents_old_executor_from_writing(self):
        task = self.store.create_task("t", ["a"], 1)
        run = self.store.create_run(task["id"])
        claimed = self.store.claim_run(run["id"], lease_seconds=60)
        token = claimed["lease_token"]
        self.store.start_step(run["id"], 0, token)
        staging = self.store.data_dir / run["id"] / ".staging" / token / "a.json"
        staging.parent.mkdir(parents=True, exist_ok=True)
        staging.write_text("{}", encoding="utf-8")
        descriptor = {"name": "a.json", "staging_path": str(staging), "bytes": 2, "sha256": "abc"}
        self.store.cancel_run(run["id"])
        with self.assertRaises(ValueError):
            self.store.finish_step(run["id"], 0, token, 1, 1, {"artifacts": ["a.json"]}, [descriptor])
        self.assertEqual(self.store.get_run(run["id"])["status"], "cancelled")
        self.assertEqual(self.store.list_artifacts(run_id=run["id"]), [])
        self.assertFalse((self.store.data_dir / run["id"] / "a.json").exists())

    def test_stale_generation_cannot_publish_staged_artifact(self):
        task = self.store.create_task("t", ["a"], 1)
        run = self.store.create_run(task["id"])
        claimed = self.store.claim_run(run["id"], lease_seconds=60)
        token1 = claimed["lease_token"]
        self.store.start_step(run["id"], 0, token1)
        staging = self.store.data_dir / run["id"] / ".staging" / token1 / "a.json"
        staging.parent.mkdir(parents=True, exist_ok=True)
        staging.write_text("{}", encoding="utf-8")
        descriptor = {"name": "a.json", "staging_path": str(staging), "bytes": 2, "sha256": "abc"}
        with sqlite3.connect(self.db) as conn:
            conn.execute("UPDATE runs SET lease_until='2000-01-01T00:00:00+00:00' WHERE id=?", (run["id"],))
        self.store.claim_run(run["id"], lease_seconds=60)
        with self.assertRaises(ValueError):
            self.store.finish_step(run["id"], 0, token1, 1, 1, {"artifacts": ["a.json"]}, [descriptor])
        self.assertEqual(self.store.list_artifacts(run_id=run["id"]), [])
        self.assertFalse((self.store.data_dir / run["id"] / "a.json").exists())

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

    def test_concurrent_retry_only_advances_once(self):
        task = self.store.create_task("t", ["生成摘要"], 1)
        run = self.store.create_run(task["id"])
        with self.assertRaises(ValueError):
            Engine(self.store).advance(run["id"])

        def retry():
            try:
                self.store.retry_run(run["id"])
                return True
            except ValueError:
                return False

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: retry(), range(2)))
        self.assertEqual(results.count(True), 1)
        self.assertEqual(self.store.get_run(run["id"])["attempt"], 2)
        self.assertEqual(self.store.get_run(run["id"])["status"], "queued")

    def test_interrupt_and_resume_uses_checkpoint(self):
        task = self.store.create_task("周报", ["拉取数据", "生成摘要", "导出报告"], 1)
        run = self.store.create_run(task["id"])
        engine = Engine(self.store)
        engine.advance(run["id"])
        engine.advance(run["id"])
        with sqlite3.connect(self.db) as conn:
            conn.execute(
                "UPDATE runs SET status='running', lease_until='2000-01-01T00:00:00+00:00', lease_token='stale' WHERE id=?",
                (run["id"],),
            )
            conn.execute(
                "UPDATE run_steps SET status='running', lease_token='stale' WHERE run_id=? AND idx=2",
                (run["id"],),
            )
        self.assertEqual(self.store.interrupt_stale(), 1)
        self.assertEqual(self.store.get_run(run["id"])["status"], "interrupted")
        resumed = self.store.resume_run(run["id"])
        self.assertEqual(resumed["status"], "queued")
        self.assertEqual(resumed["cursor"], 2)
        self.assertEqual(self.store.get_steps(run["id"])[2]["status"], "pending")
        self.assertEqual(self.store.get_steps(run["id"])[2]["lease_token"], None)

    def test_artifact_insert_is_idempotent(self):
        task = self.store.create_task("t", ["拉取数据"], 1)
        run = self.store.create_run(task["id"])
        path = Path(self.tmp.name) / "a.json"
        path.write_text("{}", encoding="utf-8")
        first = self.store.add_artifact(task["id"], run["id"], 0, "a.json", path, 2, "abc")
        second = self.store.add_artifact(task["id"], run["id"], 0, "a.json", path, 2, "abc")
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(len(self.store.list_artifacts(task_id=task["id"])), 1)

    def test_pending_ai_is_single_use_and_budgeted(self):
        self.store.save_ai_config("https://example.test/v1", "m", "enc:not-used-here", "fp")
        scope = {"destination": "https://example.test/v1", "model": "m", "messages": [{"role": "user", "content": "x"}]}
        ai = self.store.create_ai_run(
            "t",
            None,
            "judge",
            "awaiting_confirmation",
            "external",
            destination="https://example.test/v1",
            request={"messages": scope["messages"], "model": "m"},
            config_version=1,
            key_fingerprint="fp",
        )
        pending = self.store.create_pending_ai(
            "t",
            ai["id"],
            "judge",
            "https://example.test/v1",
            scope,
            domain.digest(scope),
            config_version=1,
            key_fingerprint="fp",
            model="m",
        )
        used = self.store.consume_pending_ai(pending["id"])
        self.assertEqual(used["pending"]["status"], "used")
        self.assertEqual(used["attempt"]["status"], "started")
        self.assertEqual(self.store.count_ai_attempts(), 1)
        with self.assertRaises(ValueError):
            self.store.consume_pending_ai(pending["id"])


if __name__ == "__main__":
    unittest.main()
