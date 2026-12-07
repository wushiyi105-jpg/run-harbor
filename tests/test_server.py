import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from app import server


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.httpd = server.build_server(0, Path(self.tmp.name) / "app.db", Path(self.tmp.name) / "artifacts")
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=3)
        self.tmp.cleanup()

    def _get(self, path):
        with urllib.request.urlopen(self.base + path) as response:
            return response.status, response.read().decode("utf-8")

    def _post(self, path, data):
        request = urllib.request.Request(
            self.base + path,
            data=urllib.parse.urlencode(data).encode("utf-8"),
            method="POST",
        )
        with urllib.request.urlopen(request) as response:
            return response.status, response.geturl(), response.read().decode("utf-8")

    def test_empty_pages_and_health(self):
        status, body = self._get("/healthz")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["schema"], 4)
        for path in ("/", "/app", "/app/tasks", "/app/tasks/new", "/app/assistant", "/app/me", "/app/settings", "/app/settings/ai", "/help"):
            status, body = self._get(path)
            self.assertEqual(status, 200, path)
            self.assertIn("Run Harbor", body)

    def test_create_run_advance_and_download(self):
        status, url, _ = self._post("/app/tasks", {"name": "周报批次", "steps": "拉取周报数据\n生成摘要\n导出周报", "checkpoint_every": "1"})
        self.assertEqual(status, 200)
        task_id = url.rstrip("/").split("/")[-1]
        status, url, _ = self._post(f"/app/tasks/{task_id}/runs", {})
        run_id = url.rstrip("/").split("/")[-1]
        for _ in range(3):
            status, url, _ = self._post(f"/app/runs/{run_id}/advance", {})
            self.assertEqual(status, 200)
        status, body = self._get(f"/api/runs/{run_id}")
        payload = json.loads(body)
        self.assertEqual(payload["run"]["status"], "awaiting_model")
        self.assertEqual(len(payload["artifacts"]), 4)
        status, page = self._get(f"/app/tasks/{task_id}")
        self.assertIn("正式周报未发布", page)
        self.assertIn("下载全部 ZIP", page)
        artifact_id = payload["artifacts"][0]["id"]
        with urllib.request.urlopen(self.base + f"/app/artifacts/{artifact_id}") as response:
            self.assertEqual(response.status, 200)
            self.assertTrue(response.read())
        with urllib.request.urlopen(self.base + f"/app/tasks/{task_id}/export.zip") as response:
            data = response.read()
            self.assertEqual(data[:2], b"PK")

    def test_invalid_task_returns_actionable_error(self):
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self._post("/app/tasks", {"name": "", "steps": "", "checkpoint_every": "1"})
        self.assertEqual(caught.exception.code, 400)
        body = caught.exception.read().decode("utf-8")
        self.assertIn("任务名称不能为空", body)

    def test_settings_key_is_masked_in_page(self):
        status, _, _ = self._post(
            "/app/settings/ai",
            {"base_url": "https://model.example/v1", "model": "unit-model", "api_key": "super-secret-key"},
        )
        self.assertEqual(status, 200)
        _, page = self._get("/app/settings/ai")
        self.assertNotIn("super-secret-key", page)
        self.assertIn("••••", page)

    def test_local_ai_result_is_rendered(self):
        _, url, _ = self._post("/app/tasks", {"name": "周报批次", "steps": "拉取数据\n导出报告", "checkpoint_every": "1"})
        task_id = url.rstrip("/").split("/")[-1]
        status, url, _ = self._post("/app/assistant/prepare", {"task_id": task_id, "capability": "judge", "instruction": ""})
        self.assertEqual(status, 200)
        self.assertIn("ai=", url)
        _, page = self._get(url.replace(self.base, ""))
        self.assertIn("local_rules_v1", page)


if __name__ == "__main__":
    unittest.main()
