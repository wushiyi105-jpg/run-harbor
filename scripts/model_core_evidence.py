"""Synthetic HTTP proof that Run Harbor cannot publish a formal weekly report
without model generation + model judgment bound to the same run.

CI-only: the real product runs against a temporary SQLite database and a local
OpenAI-compatible stub. No real key and no outbound network beyond 127.0.0.1.
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import re
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import domain, server


class StubModel(BaseHTTPRequestHandler):
    calls = 0
    mode = "a"

    def _json(self, code: int, payload: dict) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length) or b"{}")
        type(self).calls += 1
        if type(self).mode == "fail":
            self._json(500, {"error": {"message": "synthetic outage"}})
            return
        try:
            payload = json.loads(body["messages"][-1]["content"])
        except (KeyError, IndexError, TypeError, ValueError):
            payload = {}
        capability = payload.get("capability")
        if capability == "generate":
            label = "合成乙" if type(self).mode == "b" else "合成甲"
            content = {
                "markdown": f"# {label}摘要\n\n本周完成 141 份周报，阻塞 6 项；这是模型生成并进入正式报告的摘要。",
                "notes": ["只使用输入中的数字"],
            }
        elif capability == "judge":
            if type(self).mode == "invalid":
                content = {"decision": "bogus", "label": "非法", "score": 1, "reasons": []}
            elif type(self).mode == "high":
                content = {
                    "decision": "high",
                    "label": "建议阻断",
                    "score": 88,
                    "reasons": ["合成高风险判断"],
                    "evidence": [{"kind": "summary", "ref": "pending_summary", "quote": "阻塞"}],
                    "needs_review": ["人工复核"],
                }
            else:
                content = {
                    "decision": "medium",
                    "label": "可发布，需关注阻塞项",
                    "score": 55,
                    "reasons": ["摘要与当前运行数据一致", "阻塞项需要业务确认"],
                    "evidence": [{"kind": "summary", "ref": "pending_summary", "quote": "阻塞 6 项"}],
                    "needs_review": ["阻塞项"],
                }
        else:
            content = {"decision": "medium", "label": "合成响应", "score": 50, "reasons": [], "evidence": []}
        self._json(
            200,
            {
                "choices": [{"message": {"content": json.dumps(content, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 10},
            },
        )

    def log_message(self, *args) -> None:
        return


def request(port: int, method: str, path: str, data: dict[str, str] | None = None) -> tuple[int, dict[str, str], str]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    body = urlencode(data or {})
    conn.request(method, path, body=body, headers={"Content-Type": "application/x-www-form-urlencoded"})
    response = conn.getresponse()
    text = response.read().decode("utf-8")
    result = (response.status, dict(response.getheaders()), text)
    conn.close()
    return result


def location_id(headers: dict[str, str], key: str = "/app/tasks/") -> str:
    location = headers.get("Location", "")
    match = re.search(rf"{re.escape(key)}([a-f0-9]{{6,32}})", location)
    if not match:
        raise AssertionError(f"missing id in {location}")
    return match.group(1)


def pending_or_ai(headers: dict[str, str]) -> tuple[str, str]:
    location = headers.get("Location", "")
    pending_match = re.search(r"pending=([a-f0-9]{12})", location)
    if pending_match:
        return "pending", pending_match.group(1)
    ai_match = re.search(r"ai=([a-f0-9]{6,32})", location)
    if ai_match:
        return "ai", ai_match.group(1)
    raise AssertionError(f"missing pending/ai in {location}")


def create_run(port: int, name: str) -> tuple[str, str]:
    status, headers, body = request(
        port,
        "POST",
        "/app/tasks",
        {"name": name, "steps": "拉取周报数据\n生成摘要\n导出周报", "checkpoint_every": "1"},
    )
    assert status == 303, (status, body[:300])
    task_id = location_id(headers)
    status, headers, _ = request(port, "POST", f"/app/tasks/{task_id}/runs", {})
    assert status == 303, status
    run_id = location_id(headers, "/app/runs/")
    for _ in range(3):
        status, _, body = request(port, "POST", f"/app/runs/{run_id}/advance", {})
        assert status == 303, (status, body[:300])
    run = server.STORE.get_run(run_id)
    assert run["status"] == "awaiting_model", run["status"]
    return task_id, run_id


def configure(port: int, model_url: str) -> None:
    status, _, _ = request(
        port,
        "POST",
        "/app/settings/ai",
        {"base_url": model_url, "model": "synthetic-model", "api_key": "sk-synthetic-run-harbor-0001"},
    )
    assert status == 303, status
    config = server.ASSISTANT.config()
    assert config["configured"] is True
    assert "sk-synthetic" not in json.dumps(config, ensure_ascii=False)


def prepare_ai(port: int, task_id: str, run_id: str, capability: str) -> tuple[str, str]:
    status, headers, _ = request(
        port,
        "POST",
        "/app/assistant/prepare",
        {"task_id": task_id, "run_id": run_id, "capability": capability, "instruction": ""},
    )
    assert status == 303, status
    return pending_or_ai(headers)


def confirm(port: int, pending_id: str) -> str:
    status, headers, body = request(port, "POST", f"/app/assistant/confirm/{pending_id}", {})
    assert status == 303, (status, body[:300])
    kind, value = pending_or_ai(headers)
    assert kind == "ai", headers
    return value


def generate(port: int, task_id: str, run_id: str) -> str:
    kind, value = prepare_ai(port, task_id, run_id, "generate")
    assert kind == "pending", kind
    return confirm(port, value)


def judge(port: int, task_id: str, run_id: str) -> str:
    kind, value = prepare_ai(port, task_id, run_id, "judge")
    assert kind == "pending", kind
    return confirm(port, value)


def publish(port: int, ai_id: str) -> tuple[int, dict[str, str], str]:
    return request(port, "POST", f"/app/assistant/apply/{ai_id}", {})


def publish_full(port: int, task_id: str, run_id: str) -> dict:
    ai_id = generate(port, task_id, run_id)
    judge(port, task_id, run_id)
    status, _, _ = publish(port, ai_id)
    assert status == 303, status
    manifest = server.STORE.model_publication(run_id)["manifest"]
    assert manifest["formal"] is True
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="artifacts/model-core-evidence")
    parser.add_argument("--commit", default="")
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    checks: list[dict] = []
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        httpd = server.build_server(0, Path(tmp) / "evidence.db", Path(tmp) / "artifacts")
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        stub = ThreadingHTTPServer(("127.0.0.1", 0), StubModel)
        threading.Thread(target=stub.serve_forever, daemon=True).start()
        model_url = f"http://127.0.0.1:{stub.server_address[1]}/v1"
        port = httpd.server_address[1]

        try:
            # 1. Default BYOK/unconfigured: local steps finish, formal report never appears.
            task1, run1 = create_run(port, "未配置周报")
            status, _, body = request(port, "GET", f"/app/tasks/{task1}")
            assert status == 200 and "正式周报未发布" in body
            names1 = [item["name"] for item in server.STORE.list_artifacts(run_id=run1)]
            assert "weekly-summary.draft.md" in names1 and "weekly-report.draft.md" in names1
            assert "weekly-report.json" not in names1
            before = StubModel.calls
            kind, value = prepare_ai(port, task1, run1, "generate")
            assert kind == "ai"
            ai = server.STORE.get_ai_run(value)
            assert ai["mode"] == "local-draft" and ai["response"]["draft"] is True
            assert ai["response"]["formal"] is False
            assert StubModel.calls == before
            assert server.STORE.model_publication(run1) is None
            checks.append(
                {
                    "name": "unconfigured-run-stops-at-model-wait-no-formal-report",
                    "passed": True,
                    "run_status": run1 and server.STORE.get_run(run1)["status"],
                    "local_mode": ai["mode"],
                    "formal_publication": False,
                    "model_calls": 0,
                }
            )

            # 2. Model generation + bound judgment enables the formal publication.
            configure(port, model_url)
            StubModel.mode = "a"
            manifest1 = publish_full(port, task1, run1)
            gate = manifest1["publication_gate"]
            assert gate["provider"] == "byok"
            assert gate["summary_digest"]
            assert gate["judge_ai_run_id"] and gate["generate_ai_run_id"]
            names1 = [item["name"] for item in server.STORE.list_artifacts(run_id=run1)]
            assert {"weekly-summary.md", "weekly-report.md", "weekly-report.json"}.issubset(set(names1))
            assert server.STORE.get_run(run1)["status"] == "completed"
            status, _, body = request(port, "GET", f"/app/tasks/{task1}")
            assert "正式周报已发布" in body
            checks.append(
                {
                    "name": "model-generation-and-bound-judgment-publish-formal-report",
                    "passed": True,
                    "verdict": gate["verdict"],
                    "model": gate["model"],
                    "summary_digest": gate["summary_digest"],
                    "core_digest": gate["core_digest"],
                    "judge_ai_run_id": gate["judge_ai_run_id"],
                }
            )

            # 3. Two compliant model generations produce different formal reports.
            StubModel.mode = "a"
            task2, run2 = create_run(port, "甲周报")
            manifest_a = publish_full(port, task2, run2)
            report_a = server.STORE.artifact_for_step(run2, 900, "weekly-report.md")["sha256"]
            StubModel.mode = "b"
            task3, run3 = create_run(port, "乙周报")
            manifest_b = publish_full(port, task3, run3)
            report_b = server.STORE.artifact_for_step(run3, 900, "weekly-report.md")["sha256"]
            assert report_a != report_b
            assert manifest_a["publication_gate"]["summary_digest"] != manifest_b["publication_gate"]["summary_digest"]
            checks.append(
                {
                    "name": "two-model-generations-yield-two-formal-reports",
                    "passed": True,
                    "report_sha_a": report_a,
                    "report_sha_b": report_b,
                    "different_summary": True,
                }
            )

            # 4. Invalid judgment fails closed and the existing formal report is untouched.
            old_report = server.STORE.artifact_for_step(run3, 900, "weekly-report.md")["sha256"]
            StubModel.mode = "invalid"
            status, headers, body = request(
                port,
                "POST",
                "/app/assistant/prepare",
                {"task_id": task3, "run_id": run3, "capability": "judge", "instruction": ""},
            )
            assert status == 303
            kind, pending_id = pending_or_ai(headers)
            assert kind == "pending"
            status, confirm_headers, body = request(port, "POST", f"/app/assistant/confirm/{pending_id}", {})
            assert status == 303
            failure_page = request(port, "GET", confirm_headers.get("Location", ""))[2]
            assert "不合法" in failure_page or "判断结果" in failure_page, failure_page[-500:]
            assert server.STORE.artifact_for_step(run3, 900, "weekly-report.md")["sha256"] == old_report
            assert server.STORE.get_run(run3)["status"] == "completed"
            checks.append(
                {
                    "name": "invalid-judgment-fails-closed-old-report-preserved",
                    "passed": True,
                    "report_sha_before": old_report,
                    "report_sha_after": old_report,
                }
            )

            # 5. Upstream failure leaves only drafts and never completes the run.
            task4, run4 = create_run(port, "上游失败周报")
            names_before = {item["name"] for item in server.STORE.list_artifacts(run_id=run4)}
            StubModel.mode = "fail"
            kind, pending_id = prepare_ai(port, task4, run4, "generate")
            assert kind == "pending"
            status, confirm_headers, body = request(port, "POST", f"/app/assistant/confirm/{pending_id}", {})
            assert status == 303
            failure_page = request(port, "GET", confirm_headers.get("Location", ""))[2]
            assert "失败" in failure_page or "模型" in failure_page
            names_after = {item["name"] for item in server.STORE.list_artifacts(run_id=run4)}
            assert names_after == names_before
            assert "weekly-report.json" not in names_after
            assert server.STORE.get_run(run4)["status"] == "awaiting_model"
            assert server.STORE.model_publication(run4) is None
            checks.append(
                {
                    "name": "upstream-failure-keeps-drafts-and-no-formal-report",
                    "passed": True,
                    "run_status": "awaiting_model",
                    "formal_publication": False,
                    "draft_count": len(names_after),
                }
            )

            payload = {
                "check": "run-harbor-model-gate",
                "commit": args.commit,
                "version": domain.VERSION,
                "model": "synthetic-model",
                "provider": "byok-local-stub",
                "model_calls": StubModel.calls,
                "checks": checks,
            }
            data = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            (out / "evidence.json").write_bytes(data)
            print(json.dumps({"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data), "checks": len(checks)}))
        finally:
            httpd.shutdown()
            httpd.server_close()
            stub.shutdown()
            stub.server_close()
            thread.join(timeout=5)


if __name__ == "__main__":
    main()
