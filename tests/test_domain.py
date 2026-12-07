import unittest

from app import domain


class DomainTest(unittest.TestCase):
    def test_validate_task_and_reject_bad_input(self):
        data = domain.validate_task({"name": "周报", "steps": "拉取数据\n生成摘要\n导出报告", "checkpoint_every": "2"})
        self.assertEqual(data["steps"], ["拉取数据", "生成摘要", "导出报告"])
        self.assertEqual(data["checkpoint_every"], 2)
        for payload in (
            {"name": "", "steps": "a"},
            {"name": "x", "steps": ""},
            {"name": "x", "steps": "a", "checkpoint_every": "0"},
            {"name": "x", "steps": "a\nb", "checkpoint_every": "abc"},
        ):
            with self.assertRaises(ValueError):
                domain.validate_task(payload)

    def test_step_handlers_and_progress(self):
        self.assertEqual(domain.step_handler("拉取周报数据"), "data")
        self.assertEqual(domain.step_handler("生成摘要"), "summary")
        self.assertEqual(domain.step_handler("导出周报"), "report")
        self.assertEqual(domain.step_handler("人工复核"), "generic")
        steps = [{"status": "done"}, {"status": "pending"}, {"status": "failed"}]
        self.assertEqual(domain.progress(steps), {"total": 3, "done": 1, "percent": 33})

    def test_weekly_report_artifact_is_marked_sample(self):
        data = domain.sample_weekly_data("t")
        self.assertTrue(data["sample"])
        self.assertEqual(data["totals"]["reports"], 141)
        summary = domain.local_summary("t", data)
        self.assertIn("示例数据", summary["markdown"])
        report, manifest = domain.build_report("t", data, summary["markdown"], draft=True)
        self.assertIn("草稿状态", report)
        self.assertTrue(manifest["sample"])
        self.assertTrue(manifest["draft"])
        self.assertFalse(manifest["formal"])
        self.assertIsNone(manifest["publication_gate"])
        self.assertEqual(manifest["format"], "run-harbor-weekly-report.v1")

    def test_core_digest_ignores_status_but_binds_run_and_data(self):
        task = {"id": "t1", "name": "周报", "steps": ["拉取数据", "生成摘要", "导出周报"], "checkpoint_every": 1}
        run = {"id": "r1", "attempt": 1, "status": "running"}
        first = domain.core_digest(task, run, "data-a", "draft-a")
        task_done = dict(task)
        task_done["status"] = "completed"
        run_done = dict(run)
        run_done["status"] = "completed"
        self.assertEqual(domain.core_digest(task_done, run_done, "data-a", "draft-a"), first)
        self.assertNotEqual(domain.core_digest(task, run, "data-b", "draft-a"), first)
        self.assertNotEqual(domain.core_digest(task, run, "data-a", "draft-b"), first)
        retried = dict(run)
        retried["attempt"] = 2
        self.assertNotEqual(domain.core_digest(task, retried, "data-a", "draft-a"), first)

    def test_local_judgment_and_explanation_keep_sources(self):
        task = {"id": "t1", "name": "周报", "status": "running"}
        steps = [{"name": "拉取数据", "status": "done"}, {"name": "人工复核", "status": "pending"}]
        judgment = domain.local_judgment(task, steps)
        self.assertIn(judgment["decision"], ("low", "medium", "high"))
        self.assertEqual(judgment["evidence"][0]["ref"], "t1")
        explanation = domain.local_explanation(task, {"id": "r1", "status": "running", "last_error": None}, steps, [{"cursor": 1, "created_at": "now"}])
        self.assertEqual(explanation["sources"][0]["kind"], "task")
        self.assertIn("1/2", explanation["markdown"])

    def test_local_plan_uses_tools_then_finishes(self):
        plan = domain.local_plan(
            {"id": "t1", "name": "周报", "status": "running"},
            [{"name": "拉取数据", "status": "done"}],
            [{"name": "weekly-data.json"}],
            [{"cursor": 1}],
        )
        self.assertEqual([item["action"] for item in plan["trace"]], ["tool", "tool", "finish"])
        self.assertEqual(plan["trace"][0]["tool"], "task_snapshot")

    def test_apply_generated_summary(self):
        text = domain.apply_generated_summary("周报", "本周完成 3 份。", {"totals": {"reports": 3, "blocked": 0, "hours": 1}})
        self.assertIn("AI 生成摘要", text)
        self.assertIn("数据核对", text)
        with self.assertRaises(ValueError):
            domain.apply_generated_summary("周报", "")


if __name__ == "__main__":
    unittest.main()
