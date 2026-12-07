import json
import tempfile
import unittest
from pathlib import Path

from app.adapters.sqlite_store import Store
from app.engine import Engine


class EngineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "app.db", Path(self.tmp.name) / "artifacts")
        self.engine = Engine(self.store)

    def tearDown(self):
        self.tmp.cleanup()

    def test_weekly_report_end_to_end_is_draft_until_model_publishes(self):
        task = self.store.create_task("周报", ["拉取周报数据", "生成摘要", "导出周报"], 1)
        run = self.store.create_run(task["id"])
        finished = self.engine.advance_to_end(run["id"])
        self.assertEqual(finished["status"], "awaiting_model")
        artifacts = {item["name"]: item for item in self.store.list_artifacts(run_id=run["id"])}
        self.assertEqual(
            set(artifacts),
            {"weekly-data.json", "weekly-summary.draft.md", "weekly-report.draft.md", "weekly-report.draft.json"},
        )
        data = json.loads(Path(artifacts["weekly-data.json"]["path"]).read_text(encoding="utf-8"))
        self.assertTrue(data["sample"])
        manifest = json.loads(Path(artifacts["weekly-report.draft.json"]["path"]).read_text(encoding="utf-8"))
        self.assertTrue(manifest["draft"])
        self.assertFalse(manifest["formal"])
        self.assertIsNone(manifest["publication_gate"])
        self.assertEqual(manifest["totals"]["reports"], 141)
        self.assertFalse(self.store.has_model_publication(run["id"]))
        checkpoints = self.store.get_checkpoints(run["id"])
        self.assertEqual(checkpoints[0]["state"]["steps"][0]["status"], "done")

    def test_missing_data_step_fails_then_retry(self):
        task = self.store.create_task("周报", ["生成摘要"], 1)
        run = self.store.create_run(task["id"])
        with self.assertRaises(ValueError):
            self.engine.advance(run["id"])
        failed = self.store.get_run(run["id"])
        self.assertEqual(failed["status"], "failed")
        self.assertIn("数据步骤", failed["last_error"])
        retried = self.store.retry_run(run["id"])
        self.assertEqual(retried["attempt"], 2)

    def test_generic_step_is_honest_not_fake(self):
        task = self.store.create_task("t", ["人工复核"], 1)
        run = self.store.create_run(task["id"])
        self.engine.advance(run["id"])
        artifact = self.store.list_artifacts(run_id=run["id"])[0]
        payload = json.loads(Path(artifact["path"]).read_text(encoding="utf-8"))
        self.assertIn("没有专用业务处理器", payload["note"])

    def test_staged_artifact_is_invisible_until_step_commits(self):
        task = self.store.create_task("t", ["拉取数据"], 1)
        run = self.store.create_run(task["id"])
        claimed = self.store.claim_run(run["id"])
        token = claimed["lease_token"]
        self.store.start_step(run["id"], 0, token)
        staged = self.engine._stage_artifact(run["id"], token, 0, "staged.json", {"ok": True})
        self.assertEqual(self.store.list_artifacts(run_id=run["id"]), [])
        self.assertFalse((self.store.data_dir / run["id"] / "staged.json").exists())
        finished = self.store.finish_step(run["id"], 0, token, 1, 1, {"artifacts": ["staged.json"]}, [staged])
        self.assertEqual(finished["status"], "completed")
        artifacts = self.store.list_artifacts(run_id=run["id"])
        self.assertEqual(len(artifacts), 1)
        self.assertTrue(Path(artifacts[0]["path"]).exists())
        self.assertIn("objects", Path(artifacts[0]["path"]).parts)
        self.assertFalse((self.store.data_dir / run["id"] / "staged.json").exists())

    def test_resume_after_interruption_reruns_post_checkpoint_step(self):
        task = self.store.create_task("周报", ["拉取周报数据", "生成摘要", "导出周报"], 2)
        run = self.store.create_run(task["id"])
        self.engine.advance(run["id"])
        self.engine.advance(run["id"])
        # Simulate a process that stopped just after the checkpoint.
        self.store.interrupt_stale()
        self.store.resume_run(run["id"])
        finished = self.engine.advance_to_end(run["id"])
        self.assertEqual(finished["status"], "awaiting_model")
        names = [item["name"] for item in self.store.list_artifacts(run_id=run["id"])]
        self.assertEqual(names.count("weekly-summary.draft.md"), 1)


if __name__ == "__main__":
    unittest.main()
