import json
import sqlite3
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

from app.adapters.sqlite_store import Store
from app.assistant import Assistant, AssistantError
from app.engine import Engine


class _ModelHandler(BaseHTTPRequestHandler):
    responses: ClassVar[list] = []
    requests: ClassVar[list] = []
    status_code: ClassVar[int] = 200
    redirect_to: ClassVar[str] = ""
    entered: ClassVar = None
    release: ClassVar = None

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length).decode("utf-8")
        self.__class__.requests.append({"authorization": self.headers.get("Authorization"), "body": json.loads(body)})
        if self.__class__.entered is not None:
            self.__class__.entered.set()
        if self.__class__.release is not None:
            self.__class__.release.wait(timeout=5)
        if self.__class__.status_code != 200:
            data = b"redirected" if self.__class__.status_code < 400 else b"model error"
            self.send_response(self.__class__.status_code)
            if self.__class__.redirect_to:
                self.send_header("Location", self.__class__.redirect_to)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        response = self.__class__.responses.pop(0)
        data = json.dumps({"choices": [{"message": {"content": json.dumps(response, ensure_ascii=False)}}], "usage": {"total_tokens": 12}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args):
        return


class _FakeModel:
    def __init__(self, responses, status_code=200, redirect_to="", entered=None, release=None):
        self.handler = type(
            "Handler",
            (_ModelHandler,),
            {
                "responses": list(responses),
                "requests": [],
                "status_code": status_code,
                "redirect_to": redirect_to,
                "entered": entered,
                "release": release,
            },
        )
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self.handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    @property
    def requests(self):
        return self.handler.requests

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class AssistantTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "app.db", Path(self.tmp.name) / "artifacts")
        self.task = self.store.create_task("周报", ["拉取周报数据", "生成摘要", "导出周报"], 1)
        self.run = self.store.create_run(self.task["id"])

    def tearDown(self):
        self.tmp.cleanup()

    def _configure(self, model):
        assistant = Assistant(self.store)
        assistant.save_config(model.base, "test-model", "unit-test-secret")
        return assistant

    def _awaiting_run(self):
        finished = Engine(self.store).advance_to_end(self.run["id"])
        self.assertEqual(finished["status"], "awaiting_model")
        names = {item["name"] for item in self.store.list_artifacts(run_id=self.run["id"])}
        self.assertIn("weekly-data.json", names)
        self.assertIn("weekly-summary.draft.md", names)
        return finished

    def _judge_response(self):
        return {
            "decision": "medium",
            "label": "建议复核",
            "score": 40,
            "reasons": ["示例数据需要标注"],
            "evidence": [{"kind": "task", "ref": self.task["id"], "quote": "周报"}],
            "needs_review": ["接入真实数据源"],
        }

    def test_local_judgment_does_not_need_key(self):
        assistant = Assistant(self.store)
        prepared = assistant.prepare("judge", self.task["id"])
        self.assertEqual(prepared["mode"], "local_draft")
        self.assertEqual(prepared["ai_run"]["mode"], "local-draft")
        self.assertTrue(prepared["result"]["draft"])
        self.assertFalse(prepared["result"]["formal"])
        self.assertIn("模型任务不可用", prepared["result"]["notice"])
        self.assertEqual(prepared["result"]["evidence"][0]["ref"], self.task["id"])

    def test_invalid_run_id_is_not_silently_replaced(self):
        with self.assertRaises(AssistantError):
            Assistant(self.store).prepare("judge", self.task["id"], run_id="does-not-exist")

    def test_external_judgment_requires_confirmation_and_is_single_use(self):
        model = _FakeModel([self._judge_response()])
        self.addCleanup(model.close)
        assistant = self._configure(model)
        prepared = assistant.prepare("judge", self.task["id"])
        self.assertEqual(prepared["mode"], "external")
        self.assertIsNotNone(prepared["pending"])
        scope = prepared["pending"]["scope"]
        self.assertEqual(scope["destination"], model.base)
        self.assertIn("messages", scope)
        self.assertGreater(scope["config_version"], 0)
        self.assertTrue(scope["key_fingerprint"])
        result = assistant.confirm(prepared["pending"]["id"])
        self.assertEqual(result["result"]["decision"], "medium")
        self.assertEqual(model.requests[0]["authorization"], "Bearer unit-test-secret")
        self.assertIn("周报", model.requests[0]["body"]["messages"][1]["content"])
        self.assertEqual(self.store.count_ai_attempts(), 1)
        with self.assertRaises(ValueError):
            assistant.confirm(prepared["pending"]["id"])

    def test_concurrent_confirmation_sends_once_and_preserves_result(self):
        entered = threading.Event()
        release = threading.Event()
        model = _FakeModel([self._judge_response()], entered=entered, release=release)
        self.addCleanup(model.close)
        assistant = self._configure(model)
        prepared = assistant.prepare("judge", self.task["id"])
        outcomes = []
        errors = []

        def run():
            try:
                outcomes.append(assistant.confirm(prepared["pending"]["id"]))
            except Exception as exc:  # noqa: BLE001 - asserted below
                errors.append(exc)

        first = threading.Thread(target=run)
        second = threading.Thread(target=run)
        first.start()
        second.start()
        self.assertTrue(entered.wait(5))
        release.set()
        first.join(5)
        second.join(5)
        self.assertFalse(first.is_alive() or second.is_alive())
        self.assertEqual(len(model.requests), 1)
        self.assertEqual(len(outcomes), 1)
        self.assertEqual(len(errors), 1)
        ai = self.store.get_ai_run(prepared["ai_run"]["id"])
        self.assertEqual(ai["status"], "completed")
        self.assertEqual(ai["response"]["decision"], "medium")
        self.assertEqual(self.store.get_pending_ai(prepared["pending"]["id"])["status"], "used")
        self.assertEqual(self.store.count_ai_attempts(), 1)

    def test_stale_plan_attempt_cannot_overwrite_next_round(self):
        model = _FakeModel([
            {"action": "tool", "tool": "task_snapshot", "args": {"task_id": self.task["id"]}, "summary": "先看任务"},
            {"action": "finish", "summary": "信息足够"},
        ])
        self.addCleanup(model.close)
        assistant = self._configure(model)
        prepared = assistant.prepare("plan", self.task["id"])
        first = assistant.confirm(prepared["pending"]["id"])
        self.assertEqual(first["ai_run"]["status"], "awaiting_next")
        with sqlite3.connect(Path(self.tmp.name) / "app.db") as conn:
            first_row = conn.execute("SELECT * FROM ai_attempts ORDER BY created_at").fetchone()
        attempt1 = {"id": first_row[0], "status": first_row[8]}

        next_round = assistant.prepare_plan_round(first["ai_run"]["id"])
        entered = threading.Event()
        release = threading.Event()
        model.handler.entered = entered
        model.handler.release = release
        outcomes = []
        errors = []

        def run():
            try:
                outcomes.append(assistant.confirm(next_round["pending"]["id"]))
            except Exception as exc:  # noqa: BLE001 - asserted below
                errors.append(exc)

        worker = threading.Thread(target=run)
        worker.start()
        self.assertTrue(entered.wait(5))
        with sqlite3.connect(Path(self.tmp.name) / "app.db") as conn:
            second_row = conn.execute(
                "SELECT * FROM ai_attempts WHERE status='started' ORDER BY created_at DESC"
            ).fetchone()
        attempt2 = {"id": second_row[0], "status": second_row[8]}
        self.assertNotEqual(attempt1["id"], attempt2["id"])

        self.store.update_ai_attempt(attempt1["id"], "failed", "late failure")
        late = self.store.update_ai_run(
            first["ai_run"]["id"],
            expected_status="sending",
            expected_attempt_id=attempt1["id"],
            status="completed",
            response={"late": True},
            trace=[{"round": 99}],
        )
        self.assertEqual(late["status"], "sending")
        self.assertEqual(late["active_attempt_id"], attempt2["id"])
        self.assertEqual(late["response"], {"next": "confirm_next"})
        self.assertEqual(late["trace"], first["trace"])

        release.set()
        worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(len(outcomes), 1)
        done = outcomes[0]["ai_run"]
        self.assertEqual(done["status"], "completed")
        self.assertEqual(len(done["trace"]), 2)
        self.assertEqual(len(model.requests), 2)
        self.assertEqual(self.store.count_ai_attempts(), 2)
        self.assertEqual(self.store.get_ai_attempt(attempt1["id"])["status"], "success")
        self.assertEqual(self.store.get_ai_attempt(attempt2["id"])["status"], "success")

        self.store.update_ai_attempt(attempt1["id"], "failed", "late after completion")
        late_again = self.store.update_ai_run(
            first["ai_run"]["id"],
            expected_status="sending",
            expected_attempt_id=attempt1["id"],
            status="failed",
            response={"late": True},
        )
        self.assertEqual(late_again["status"], "completed")
        self.assertEqual(late_again["response"], {"stop_reason": "model_finished"})

    def test_config_change_after_preview_rejects_send(self):
        model = _FakeModel([self._judge_response()])
        self.addCleanup(model.close)
        assistant = self._configure(model)
        prepared = assistant.prepare("judge", self.task["id"])
        assistant.save_config(model.base, "other-model")
        with self.assertRaises(AssistantError):
            assistant.confirm(prepared["pending"]["id"])
        self.assertEqual(model.requests, [])
        self.assertEqual(self.store.count_ai_attempts(), 0)
        self.assertEqual(self.store.get_ai_run(prepared["ai_run"]["id"])["status"], "invalidated")

    def test_base_url_change_after_preview_rejects_send(self):
        model = _FakeModel([self._judge_response()])
        self.addCleanup(model.close)
        assistant = self._configure(model)
        prepared = assistant.prepare("judge", self.task["id"])
        assistant.save_config(model.base.rsplit("/", 1)[0] + "/v2", "test-model")
        with self.assertRaises(AssistantError):
            assistant.confirm(prepared["pending"]["id"])
        self.assertEqual(model.requests, [])
        self.assertEqual(self.store.count_ai_attempts(), 0)
        self.assertEqual(self.store.get_ai_run(prepared["ai_run"]["id"])["status"], "invalidated")

    def test_key_replacement_after_preview_rejects_send(self):
        model = _FakeModel([self._judge_response()])
        self.addCleanup(model.close)
        assistant = self._configure(model)
        prepared = assistant.prepare("judge", self.task["id"])
        assistant.save_config(model.base, "test-model", "replacement-secret")
        with self.assertRaises(AssistantError):
            assistant.confirm(prepared["pending"]["id"])
        self.assertEqual(model.requests, [])
        self.assertEqual(self.store.count_ai_attempts(), 0)
        self.assertEqual(self.store.get_ai_run(prepared["ai_run"]["id"])["status"], "invalidated")

    def test_key_delete_after_preview_rejects_send(self):
        model = _FakeModel([self._judge_response()])
        self.addCleanup(model.close)
        assistant = self._configure(model)
        prepared = assistant.prepare("judge", self.task["id"])
        assistant.save_config("", "", clear=True)
        with self.assertRaises(AssistantError):
            assistant.confirm(prepared["pending"]["id"])
        self.assertEqual(model.requests, [])
        self.assertEqual(self.store.count_ai_attempts(), 0)

    def test_message_tamper_is_rejected_before_send(self):
        model = _FakeModel([self._judge_response()])
        self.addCleanup(model.close)
        assistant = self._configure(model)
        prepared = assistant.prepare("judge", self.task["id"])
        with sqlite3.connect(Path(self.tmp.name) / "app.db") as conn:
            row = conn.execute("SELECT scope FROM pending_ai WHERE id=?", (prepared["pending"]["id"],)).fetchone()
            scope = json.loads(row[0])
            scope["messages"][1]["content"] = "被篡改的消息"
            conn.execute("UPDATE pending_ai SET scope=? WHERE id=?", (json.dumps(scope, ensure_ascii=False), prepared["pending"]["id"]))
        with self.assertRaises(AssistantError):
            assistant.confirm(prepared["pending"]["id"])
        self.assertEqual(model.requests, [])
        self.assertEqual(self.store.count_ai_attempts(), 0)

    def test_cancel_pending_does_not_consume_budget(self):
        model = _FakeModel([self._judge_response()])
        self.addCleanup(model.close)
        assistant = self._configure(model)
        prepared = assistant.prepare("judge", self.task["id"])
        cancelled = assistant.cancel_pending(prepared["pending"]["id"])
        self.assertEqual(cancelled["status"], "cancelled")
        with self.assertRaises(AssistantError):
            assistant.confirm(prepared["pending"]["id"])
        self.assertEqual(model.requests, [])
        self.assertEqual(self.store.count_ai_attempts(), 0)

    def test_redirect_is_rejected_without_following(self):
        model = _FakeModel([], status_code=302, redirect_to="/elsewhere")
        self.addCleanup(model.close)
        assistant = self._configure(model)
        prepared = assistant.prepare("judge", self.task["id"])
        with self.assertRaises(AssistantError):
            assistant.confirm(prepared["pending"]["id"])
        self.assertEqual(len(model.requests), 1)
        with sqlite3.connect(Path(self.tmp.name) / "app.db") as conn:
            status = conn.execute("SELECT status FROM ai_attempts").fetchone()[0]
        self.assertEqual(status, "failed")
        self.assertEqual(self.store.count_ai_attempts(), 1)

    def test_daily_budget_blocks_second_send_and_resets_by_utc_day(self):
        model = _FakeModel([self._judge_response(), self._judge_response()])
        self.addCleanup(model.close)
        assistant = self._configure(model)
        self.store.set_setting("ai_daily_limit", "1")
        first = assistant.prepare("judge", self.task["id"])
        assistant.confirm(first["pending"]["id"])
        second = assistant.prepare("judge", self.task["id"])
        with self.assertRaises(AssistantError):
            assistant.confirm(second["pending"]["id"])
        self.assertEqual(len(model.requests), 1)
        with sqlite3.connect(Path(self.tmp.name) / "app.db") as conn:
            conn.execute("UPDATE ai_attempts SET day_utc='2000-01-01'")
        third = assistant.prepare("judge", self.task["id"])
        assistant.confirm(third["pending"]["id"])
        self.assertEqual(len(model.requests), 2)

    def test_external_plan_rounds_use_real_tool_observations(self):
        model = _FakeModel([
            {"action": "tool", "tool": "task_snapshot", "args": {"task_id": self.task["id"]}, "summary": "先看任务"},
            {"action": "tool", "tool": "list_artifacts", "args": {"task_id": self.task["id"]}, "summary": "再看产物"},
            {"action": "finish", "summary": "信息足够，可以继续执行"},
        ])
        self.addCleanup(model.close)
        assistant = self._configure(model)
        prepared = assistant.prepare("plan", self.task["id"])
        first = assistant.confirm(prepared["pending"]["id"])
        self.assertEqual(first["ai_run"]["status"], "awaiting_next")
        self.assertEqual(first["trace"][0]["observation"]["task"]["id"], self.task["id"])
        next_round = assistant.prepare_plan_round(first["ai_run"]["id"])
        second = assistant.confirm(next_round["pending"]["id"])
        self.assertEqual(second["trace"][1]["observation"]["count"], 0)
        third_round = assistant.prepare_plan_round(second["ai_run"]["id"])
        third = assistant.confirm(third_round["pending"]["id"])
        self.assertEqual(third["ai_run"]["status"], "completed")
        self.assertEqual(len(third["trace"]), 3)
        self.assertIn('"observation"', model.requests[1]["body"]["messages"][1]["content"])

    def test_plan_can_choose_checkpoint_after_observation(self):
        model = _FakeModel([
            {"action": "tool", "tool": "task_snapshot", "args": {"task_id": self.task["id"]}, "summary": "先看任务"},
            {"action": "tool", "tool": "checkpoint_status", "args": {"run_id": self.run["id"]}, "summary": "再看检查点"},
            {"action": "finish", "summary": "检查点已核对"},
        ])
        self.addCleanup(model.close)
        assistant = self._configure(model)
        prepared = assistant.prepare("plan", self.task["id"], run_id=self.run["id"])
        first = assistant.confirm(prepared["pending"]["id"])
        next_round = assistant.prepare_plan_round(first["ai_run"]["id"])
        second = assistant.confirm(next_round["pending"]["id"])
        self.assertEqual(second["trace"][1]["tool"], "checkpoint_status")
        self.assertIn("cursors", second["trace"][1]["observation"])
        third_round = assistant.prepare_plan_round(second["ai_run"]["id"])
        third = assistant.confirm(third_round["pending"]["id"])
        self.assertEqual(third["ai_run"]["status"], "completed")

    def test_tool_cannot_escape_task_scope(self):
        model = _FakeModel([
            {"action": "tool", "tool": "task_snapshot", "args": {"task_id": "other-task"}, "summary": "越界"}
        ])
        self.addCleanup(model.close)
        assistant = self._configure(model)
        prepared = assistant.prepare("plan", self.task["id"])
        with self.assertRaises(AssistantError):
            assistant.confirm(prepared["pending"]["id"])
        self.assertEqual(self.store.get_ai_run(prepared["ai_run"]["id"])["status"], "failed")

    def test_model_generate_and_judge_publish_formal_report(self):
        self._awaiting_run()
        model = _FakeModel(
            [
                {"markdown": "# 周报摘要\n\n本周完成 141 份，阻塞 6 项。", "notes": ["使用输入数字"]},
                self._judge_response(),
            ]
        )
        self.addCleanup(model.close)
        assistant = self._configure(model)
        generated = assistant.prepare("generate", self.task["id"], run_id=self.run["id"])
        assistant.confirm(generated["pending"]["id"])
        judged = assistant.prepare("judge", self.task["id"], run_id=self.run["id"])
        assistant.confirm(judged["pending"]["id"])
        artifact = assistant.apply_generate(generated["ai_run"]["id"])
        self.assertEqual(artifact["name"], "weekly-report.json")
        manifest = json.loads(Path(artifact["path"]).read_text(encoding="utf-8"))
        self.assertTrue(manifest["formal"])
        self.assertFalse(manifest["draft"])
        gate = manifest["publication_gate"]
        self.assertEqual(gate["generate_ai_run_id"], generated["ai_run"]["id"])
        self.assertEqual(gate["judge_ai_run_id"], judged["ai_run"]["id"])
        self.assertEqual(gate["verdict"], "medium")
        names = {item["name"] for item in self.store.list_artifacts(run_id=self.run["id"])}
        self.assertTrue({"weekly-summary.md", "weekly-report.md", "weekly-report.json"}.issubset(names))
        self.assertEqual(self.store.get_run(self.run["id"])["status"], "completed")
        self.assertEqual(self.store.get_task(self.task["id"])["status"], "completed")

    def _publish_fixture(self):
        self._awaiting_run()
        model = _FakeModel(
            [
                {"markdown": "# 周报摘要\n\n本周完成 141 份，阻塞 6 项。", "notes": ["使用输入数字"]},
                self._judge_response(),
            ]
        )
        self.addCleanup(model.close)
        assistant = self._configure(model)
        generated = assistant.prepare("generate", self.task["id"], run_id=self.run["id"])
        assistant.confirm(generated["pending"]["id"])
        judged = assistant.prepare("judge", self.task["id"], run_id=self.run["id"])
        assistant.confirm(judged["pending"]["id"])
        return assistant, generated, judged

    def test_repeat_publication_is_idempotent(self):
        assistant, generated, judged = self._publish_fixture()
        first = assistant.apply_generate(generated["ai_run"]["id"])
        second = assistant.apply_generate(generated["ai_run"]["id"])
        self.assertEqual(first["id"], second["id"])
        artifacts = self.store.list_artifacts(run_id=self.run["id"])
        for name in ("weekly-summary.md", "weekly-report.md", "weekly-report.json"):
            self.assertEqual(sum(1 for item in artifacts if item["name"] == name), 1)
        manifest = json.loads(Path(second["path"]).read_text(encoding="utf-8"))
        self.assertEqual(manifest["publication_gate"]["judge_ai_run_id"], judged["ai_run"]["id"])
        self.assertEqual(self.store.get_run(self.run["id"])["status"], "completed")

    def test_data_change_after_checks_is_rejected(self):
        assistant, generated, _ = self._publish_fixture()
        original = self.store.publish_model_bundle

        def mutate_data(task_id, run_id, contents, gate, step_index=900):
            data = next(
                item for item in self.store.list_artifacts(run_id=run_id) if item["name"] == "weekly-data.json"
            )
            payload = json.loads(Path(data["path"]).read_text(encoding="utf-8"))
            payload["totals"]["reports"] += 1
            Path(data["path"]).write_text(json.dumps(payload), encoding="utf-8")
            return original(task_id, run_id, contents, gate, step_index)

        self.store.publish_model_bundle = mutate_data
        with self.assertRaisesRegex(ValueError, "数据"):
            assistant.apply_generate(generated["ai_run"]["id"])
        self.assertFalse(
            any(item["name"] == "weekly-report.json" for item in self.store.list_artifacts(run_id=self.run["id"]))
        )
        self.assertEqual(self.store.get_run(self.run["id"])["status"], "awaiting_model")

    def test_newer_judgment_after_checks_is_rejected(self):
        assistant, generated, judged = self._publish_fixture()
        old_judgment = self.store.get_ai_run(judged["ai_run"]["id"])
        original = self.store.publish_model_bundle

        def add_new_judgment(task_id, run_id, contents, gate, step_index=900):
            self.store.create_ai_run(
                task_id,
                run_id,
                "judge",
                "completed",
                old_judgment["mode"],
                destination=old_judgment["destination"],
                request=old_judgment["request"],
                response=old_judgment["response"],
            )
            return original(task_id, run_id, contents, gate, step_index)

        self.store.publish_model_bundle = add_new_judgment
        with self.assertRaisesRegex(ValueError, "判断"):
            assistant.apply_generate(generated["ai_run"]["id"])
        self.assertFalse(
            any(item["name"] == "weekly-report.json" for item in self.store.list_artifacts(run_id=self.run["id"]))
        )

    def test_two_barrier_publications_are_idempotent(self):
        assistant, generated, _ = self._publish_fixture()
        barrier = threading.Barrier(2)
        original = self.store.publish_model_bundle
        outcomes = []
        errors = []

        def synchronized(task_id, run_id, contents, gate, step_index=900):
            barrier.wait(timeout=5)
            return original(task_id, run_id, contents, gate, step_index)

        def publish():
            try:
                outcomes.append(assistant.apply_generate(generated["ai_run"]["id"]))
            except Exception as exc:  # noqa: BLE001 - asserted below
                errors.append(exc)

        self.store.publish_model_bundle = synchronized
        threads = [threading.Thread(target=publish) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertEqual(len(outcomes), 2)
        self.assertEqual(errors, [])
        self.assertEqual(outcomes[0]["id"], outcomes[1]["id"])
        artifacts = self.store.list_artifacts(run_id=self.run["id"])
        self.assertEqual(sum(1 for item in artifacts if item["name"] == "weekly-report.json"), 1)
        self.assertEqual(self.store.get_run(self.run["id"])["status"], "completed")

    def test_status_update_interruption_rolls_back_package(self):
        assistant, generated, _ = self._publish_fixture()
        with sqlite3.connect(self.store.path) as conn:
            conn.execute(
                "CREATE TRIGGER synthetic_complete_failure BEFORE UPDATE OF status ON runs"
                " WHEN NEW.status='completed' BEGIN SELECT RAISE(ABORT,'synthetic completion failure'); END"
            )
        with self.assertRaises(sqlite3.IntegrityError):
            assistant.apply_generate(generated["ai_run"]["id"])
        names = {item["name"] for item in self.store.list_artifacts(run_id=self.run["id"])}
        self.assertNotIn("weekly-summary.md", names)
        self.assertNotIn("weekly-report.md", names)
        self.assertNotIn("weekly-report.json", names)
        self.assertEqual(self.store.get_run(self.run["id"])["status"], "awaiting_model")
        with sqlite3.connect(self.store.path) as conn:
            conn.execute("DROP TRIGGER synthetic_complete_failure")
        self.assertEqual(assistant.apply_generate(generated["ai_run"]["id"])["name"], "weekly-report.json")
        self.assertEqual(self.store.get_run(self.run["id"])["status"], "completed")

    def test_apply_requires_same_summary_judgment(self):
        self._awaiting_run()
        model = _FakeModel([{"markdown": "# 摘要\n\n本周 141 份。", "notes": []}])
        self.addCleanup(model.close)
        assistant = self._configure(model)
        generated = assistant.prepare("generate", self.task["id"], run_id=self.run["id"])
        assistant.confirm(generated["pending"]["id"])
        with self.assertRaises(AssistantError):
            assistant.apply_generate(generated["ai_run"]["id"])
        names = {item["name"] for item in self.store.list_artifacts(run_id=self.run["id"])}
        self.assertNotIn("weekly-report.json", names)
        self.assertEqual(self.store.get_run(self.run["id"])["status"], "awaiting_model")

    def test_high_judgment_blocks_publication(self):
        self._awaiting_run()
        high = dict(self._judge_response())
        high["decision"] = "high"
        model = _FakeModel([{"markdown": "# 摘要\n\n本周 141 份。", "notes": []}, high])
        self.addCleanup(model.close)
        assistant = self._configure(model)
        generated = assistant.prepare("generate", self.task["id"], run_id=self.run["id"])
        assistant.confirm(generated["pending"]["id"])
        judged = assistant.prepare("judge", self.task["id"], run_id=self.run["id"])
        assistant.confirm(judged["pending"]["id"])
        with self.assertRaises(AssistantError):
            assistant.apply_generate(generated["ai_run"]["id"])
        self.assertFalse(any(item["name"] == "weekly-report.json" for item in self.store.list_artifacts(run_id=self.run["id"])))

    def test_model_failure_keeps_drafts_and_no_formal_result(self):
        self._awaiting_run()
        model = _FakeModel([])
        model.handler.status_code = 500
        self.addCleanup(model.close)
        assistant = self._configure(model)
        generated = assistant.prepare("generate", self.task["id"], run_id=self.run["id"])
        with self.assertRaises(AssistantError):
            assistant.confirm(generated["pending"]["id"])
        names = {item["name"] for item in self.store.list_artifacts(run_id=self.run["id"])}
        self.assertTrue({"weekly-summary.draft.md", "weekly-report.draft.md", "weekly-report.draft.json"}.issubset(names))
        self.assertNotIn("weekly-report.json", names)
        self.assertEqual(self.store.get_ai_run(generated["ai_run"]["id"])["status"], "failed")
        self.assertEqual(self.store.get_run(self.run["id"])["status"], "awaiting_model")

    def test_local_generate_result_is_explicit_draft(self):
        prepared = Assistant(self.store).prepare("generate", self.task["id"], run_id=self.run["id"])
        self.assertEqual(prepared["mode"], "local_draft")
        self.assertTrue(prepared["result"]["draft"])
        self.assertFalse(prepared["result"]["formal"])
        self.assertEqual(prepared["result"]["generated_by"], "local_rules_v1")

    def test_config_masks_key(self):
        model = _FakeModel([])
        self.addCleanup(model.close)
        assistant = self._configure(model)
        config = assistant.config()
        self.assertTrue(config["configured"])
        self.assertNotIn("unit-test-secret", json.dumps(config, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
