import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

from app.adapters.sqlite_store import Store
from app.assistant import Assistant, AssistantError


class _ModelHandler(BaseHTTPRequestHandler):
    responses: ClassVar[list] = []
    requests: ClassVar[list] = []

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length).decode("utf-8")
        self.__class__.requests.append({"authorization": self.headers.get("Authorization"), "body": json.loads(body)})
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
    def __init__(self, responses):
        self.handler = type("Handler", (_ModelHandler,), {"responses": list(responses), "requests": []})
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
        self.store.set_setting("ai_base_url", model.base)
        self.store.set_setting("ai_model", "test-model")
        helper = Assistant(self.store)
        self.store.set_setting("ai_key", helper.vault.encrypt("unit-test-secret"))
        return Assistant(self.store)

    def test_local_judgment_does_not_need_key(self):
        assistant = Assistant(self.store)
        prepared = assistant.prepare("judge", self.task["id"])
        self.assertEqual(prepared["mode"], "local")
        self.assertEqual(prepared["ai_run"]["mode"], "local")
        self.assertEqual(prepared["result"]["evidence"][0]["ref"], self.task["id"])

    def test_invalid_run_id_is_not_silently_replaced(self):
        with self.assertRaises(AssistantError):
            Assistant(self.store).prepare("judge", self.task["id"], run_id="does-not-exist")

    def test_external_judgment_requires_confirmation_and_is_single_use(self):
        model = _FakeModel([
            {
                "decision": "medium",
                "label": "建议复核",
                "score": 40,
                "reasons": ["示例数据需要标注"],
                "evidence": [{"kind": "task", "ref": self.task["id"], "quote": "周报"}],
                "needs_review": ["接入真实数据源"],
            }
        ])
        self.addCleanup(model.close)
        assistant = self._configure(model)
        prepared = assistant.prepare("judge", self.task["id"])
        self.assertEqual(prepared["mode"], "external")
        self.assertIsNotNone(prepared["pending"])
        self.assertEqual(prepared["pending"]["scope"]["destination"], model.base)
        self.assertIn("messages", prepared["pending"]["scope"])
        result = assistant.confirm(prepared["pending"]["id"])
        self.assertEqual(result["result"]["decision"], "medium")
        self.assertEqual(model.requests[0]["authorization"], "Bearer unit-test-secret")
        self.assertIn("周报", model.requests[0]["body"]["messages"][1]["content"])
        with self.assertRaises(ValueError):
            assistant.confirm(prepared["pending"]["id"])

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

    def test_generate_can_be_saved_as_artifact(self):
        model = _FakeModel([{"markdown": "本周完成 141 份周报。", "notes": ["使用现有数字"]}])
        self.addCleanup(model.close)
        assistant = self._configure(model)
        prepared = assistant.prepare("generate", self.task["id"])
        assistant.confirm(prepared["pending"]["id"])
        artifact = assistant.apply_generate(prepared["ai_run"]["id"])
        self.assertEqual(artifact["name"], "ai-summary.md")
        self.assertTrue(Path(artifact["path"]).exists())
        self.assertIn("AI 生成摘要", Path(artifact["path"]).read_text(encoding="utf-8"))

    def test_config_masks_key(self):
        model = _FakeModel([])
        self.addCleanup(model.close)
        assistant = self._configure(model)
        config = assistant.config()
        self.assertTrue(config["configured"])
        self.assertNotIn("unit-test-secret", json.dumps(config, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
