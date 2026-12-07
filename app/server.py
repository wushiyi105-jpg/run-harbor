"""HTTP entry point and routes for Run Harbor."""

from __future__ import annotations

import argparse
import io
import json
import mimetypes
import re
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode, urlparse

from . import domain, ui
from .adapters.sqlite_store import Store
from .assistant import Assistant, AssistantError
from .engine import Engine

STORE = None
ENGINE = None
ASSISTANT = None


def _redirect(location):
    return 303, {"Location": location}, b""


def _json(data):
    return 200, {"Content-Type": "application/json; charset=utf-8"}, json.dumps(data, ensure_ascii=False).encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    server_version = "RunHarbor/" + domain.VERSION

    def _send(self, code, headers, body):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _html(self, body, code=200):
        return self._send(code, {"Content-Type": "text/html; charset=utf-8"}, body)

    def _read_form(self):
        length = min(int(self.headers.get("Content-Length", "0") or 0), 1_500_000)
        raw = self.rfile.read(length).decode("utf-8", "replace")
        return {key: values[-1] for key, values in parse_qs(raw, keep_blank_values=True).items()}

    def _error_page(self, message, code=400, active=""):
        body = f'<div class="card"><h1>操作没有完成</h1><p>{ui.esc(message)}</p><div class="actions"><a class="btn" href="/app">返回工作台</a><a class="btn ghost" href="/help">查看帮助</a></div></div>'
        return self._html(ui.layout("操作未完成", body, active=active, error=message), code)

    def _redirect_query(self, path, **params):
        return self._redirect(path + ("?" + urlencode(params) if params else ""))

    def _redirect(self, location):
        return self._send(303, {"Location": location}, b"")

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        query = {key: values[-1] for key, values in parse_qs(parsed.query, keep_blank_values=True).items()}
        try:
            if path == "/":
                return self._html(ui.landing())
            if path == "/healthz":
                return self._send(*_json({"ok": True, "version": domain.VERSION, "schema": STORE.schema_version()}))
            if path == "/app":
                return self._html(ui.workbench(STORE.list_tasks(), STORE.list_runs(), STORE.list_artifacts()))
            if path == "/app/tasks":
                return self._html(ui.tasks_page(STORE.list_tasks()))
            if path == "/app/tasks/new":
                return self._html(ui.new_task())
            if path == "/app/assistant":
                return self._assistant_page(query)
            if path == "/app/me":
                return self._html(
                    ui.me_page(
                        {"display_name": STORE.get_setting("display_name", "本机用户")},
                        {
                            "tasks": len(STORE.list_tasks()),
                            "runs": len(STORE.list_runs(limit=1000)),
                            "artifacts": len(STORE.list_artifacts()),
                        },
                    )
                )
            if path == "/app/settings":
                return self._html(
                    ui.settings_page(
                        ASSISTANT.config(),
                        {"display_name": STORE.get_setting("display_name", "本机用户")},
                        flash=query.get("msg"),
                        error=query.get("error"),
                    )
                )
            if path == "/app/settings/ai":
                return self._html(ui.ai_settings_page(ASSISTANT.config(), flash=query.get("msg"), error=query.get("error")))
            if path == "/help":
                return self._html(ui.help_page())
            match = re.fullmatch(r"/app/tasks/([a-f0-9]{6,32})", path)
            if match:
                return self._task_page(match.group(1), query)
            match = re.fullmatch(r"/app/runs/([a-f0-9]{6,32})", path)
            if match:
                return self._run_page(match.group(1), query)
            match = re.fullmatch(r"/app/artifacts/([a-f0-9]{6,32})", path)
            if match:
                return self._artifact_download(match.group(1))
            match = re.fullmatch(r"/app/tasks/([a-f0-9]{6,32})/export.zip", path)
            if match:
                return self._zip_download(match.group(1))
            if path == "/api/tasks":
                return self._send(*_json(STORE.list_tasks()))
            match = re.fullmatch(r"/api/tasks/([a-f0-9]{6,32})", path)
            if match:
                task = STORE.get_task(match.group(1))
                if not task:
                    return self._send(404, {"Content-Type": "application/json"}, json.dumps({"error": "not found"}))
                return self._send(
                    *_json(
                        {
                            "task": task,
                            "runs": STORE.list_runs(task["id"]),
                            "artifacts": STORE.list_artifacts(task_id=task["id"]),
                        }
                    )
                )
            match = re.fullmatch(r"/api/runs/([a-f0-9]{6,32})", path)
            if match:
                run = STORE.get_run(match.group(1))
                if not run:
                    return self._send(404, {"Content-Type": "application/json"}, json.dumps({"error": "not found"}))
                return self._send(
                    *_json(
                        {
                            "run": run,
                            "steps": STORE.get_steps(run["id"]),
                            "checkpoints": STORE.get_checkpoints(run["id"]),
                            "artifacts": STORE.list_artifacts(run_id=run["id"]),
                        }
                    )
                )
            return self._error_page("页面不存在。", 404)
        except (ValueError, AssistantError) as exc:
            return self._error_page(str(exc))

    def _task_page(self, task_id, query):
        task = STORE.get_task(task_id)
        if not task:
            return self._error_page("任务不存在。", 404)
        runs = STORE.list_runs(task_id)
        latest = runs[0] if runs else None
        steps = STORE.get_steps(latest["id"]) if latest else []
        checkpoints = STORE.get_checkpoints(latest["id"]) if latest else []
        publication = STORE.model_publication(latest["id"]) if latest else None
        return self._html(
            ui.task_page(
                task,
                runs,
                STORE.list_artifacts(task_id=task_id),
                checkpoints,
                STORE.list_events(task_id=task_id, limit=30),
                latest_steps=steps,
                publication=publication,
                flash=query.get("msg"),
                error=query.get("error"),
            )
        )

    def _run_page(self, run_id, query):
        run = STORE.get_run(run_id)
        if not run:
            return self._error_page("运行不存在。", 404)
        task = STORE.get_task(run["task_id"])
        return self._html(
            ui.run_page(
                run,
                task,
                STORE.get_steps(run_id),
                STORE.get_checkpoints(run_id),
                STORE.list_artifacts(run_id=run_id),
                STORE.list_events(run_id=run_id),
                publication=STORE.model_publication(run_id),
                flash=query.get("msg"),
                error=query.get("error"),
            )
        )

    def _assistant_page(self, query):
        tasks = STORE.list_tasks()
        task = STORE.get_task(query.get("task_id")) if query.get("task_id") else (tasks[0] if tasks else None)
        pending = STORE.get_pending_ai(query.get("pending")) if query.get("pending") else None
        ai = STORE.get_ai_run(query.get("ai")) if query.get("ai") else None
        if ai and not pending:
            pending = next(
                (item for item in STORE.list_pending_ai(ai["task_id"]) if item["ai_run_id"] == ai["id"] and item["status"] == "pending"),
                None,
            )
        result = ai.get("response") if ai else None
        trace = ai.get("trace") if ai and ai.get("capability") == "plan" else None
        return self._html(
            ui.assistant_page(
                tasks,
                task,
                STORE.list_ai_runs(limit=10),
                ASSISTANT.config(),
                pending=pending,
                ai=ai,
                result=result,
                trace=trace,
                error=query.get("error"),
                flash=query.get("msg"),
                capability=query.get("capability") or (ai["capability"] if ai else "judge"),
            )
        )

    def _artifact_download(self, artifact_id):
        artifact = STORE.get_artifact(artifact_id)
        if not artifact:
            return self._error_page("产物不存在。", 404)
        path = Path(artifact["path"]).resolve()
        try:
            path.relative_to(STORE.data_dir.resolve())
        except ValueError:
            return self._error_page("产物路径无效。", 400)
        if not path.exists():
            return self._error_page("产物文件已丢失。", 404)
        body = path.read_bytes()
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        filename = quote(path.name)
        return self._send(
            200,
            {
                "Content-Type": mime,
                "Content-Disposition": f"attachment; filename*=UTF-8''{filename}",
            },
            body,
        )

    def _zip_download(self, task_id):
        task = STORE.get_task(task_id)
        if not task:
            return self._error_page("任务不存在。", 404)
        artifacts = STORE.list_artifacts(task_id=task_id)
        if not artifacts:
            return self._error_page("该任务还没有可下载的产物。", 404)
        runs = STORE.list_runs(task_id, limit=1)
        publication = STORE.model_publication(runs[0]["id"]) if runs else None
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for artifact in artifacts:
                path = Path(artifact["path"])
                if path.exists():
                    archive.write(path, arcname=artifact["name"])
            archive.writestr(
                "manifest.json",
                json.dumps(
                    {
                        "task": task["name"],
                        "formal": bool(publication),
                        "publication_gate": (publication["manifest"].get("publication_gate") if publication else None),
                        "artifacts": [{"name": a["name"], "sha256": a["sha256"]} for a in artifacts],
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
            )
        return self._send(
            200,
            {
                "Content-Type": "application/zip",
                "Content-Disposition": f"attachment; filename*=UTF-8''{quote(task['name'] + '.zip')}",
            },
            buffer.getvalue(),
        )

    def do_POST(self):
        path = urlparse(self.path).path
        form = self._read_form()
        try:
            if path == "/app/tasks":
                data = domain.validate_task(form)
                task = STORE.create_task(data["name"], data["steps"], data["checkpoint_every"])
                return self._redirect(f"/app/tasks/{task['id']}")
            match = re.fullmatch(r"/app/tasks/([a-f0-9]{6,32})/runs", path)
            if match:
                run = STORE.create_run(match.group(1))
                return self._redirect(f"/app/runs/{run['id']}")
            match = re.fullmatch(r"/app/runs/([a-f0-9]{6,32})/(advance|cancel|retry|resume)", path)
            if match:
                run_id, action = match.groups()
                run = STORE.get_run(run_id)
                if not run:
                    raise ValueError("运行不存在")
                if action == "advance":
                    ENGINE.advance(run_id)
                elif action == "cancel":
                    STORE.cancel_run(run_id)
                elif action == "retry":
                    STORE.retry_run(run_id)
                else:
                    STORE.resume_run(run_id)
                return self._redirect(f"/app/runs/{run_id}")
            if path == "/app/assistant/prepare":
                task_id = form.get("task_id", "")
                capability = form.get("capability", "judge")
                prepared = ASSISTANT.prepare(capability, task_id, form.get("run_id") or None, form.get("instruction", ""))
                if prepared["pending"]:
                    return self._redirect(f"/app/assistant?task_id={task_id}&pending={prepared['pending']['id']}&capability={capability}")
                return self._redirect(f"/app/assistant?task_id={task_id}&ai={prepared['ai_run']['id']}&capability={capability}")
            match = re.fullmatch(r"/app/assistant/confirm/([a-f0-9]{6,32})", path)
            if match:
                try:
                    result = ASSISTANT.confirm(match.group(1))
                    ai = result["ai_run"]
                except (AssistantError, ValueError) as exc:
                    pending = STORE.get_pending_ai(match.group(1))
                    task_id = pending["task_id"] if pending else ""
                    return self._redirect_query("/app/assistant", task_id=task_id, error=str(exc))
                return self._redirect(f"/app/assistant?task_id={ai['task_id']}&ai={ai['id']}")
            match = re.fullmatch(r"/app/assistant/cancel/([a-f0-9]{6,32})", path)
            if match:
                pending = ASSISTANT.cancel_pending(match.group(1))
                return self._redirect(f"/app/assistant?task_id={pending['task_id']}")
            match = re.fullmatch(r"/app/assistant/continue/([a-f0-9]{6,32})", path)
            if match:
                result = ASSISTANT.prepare_plan_round(match.group(1))
                ai = result["ai_run"]
                return self._redirect(f"/app/assistant?task_id={ai['task_id']}&pending={result['pending']['id']}&ai={ai['id']}&capability=plan")
            match = re.fullmatch(r"/app/assistant/apply/([a-f0-9]{6,32})", path)
            if match:
                try:
                    artifact = ASSISTANT.apply_generate(match.group(1))
                except (AssistantError, ValueError) as exc:
                    ai = STORE.get_ai_run(match.group(1))
                    return self._redirect_query("/app/assistant", task_id=ai["task_id"] if ai else "", error=str(exc))
                return self._redirect_query(f"/app/tasks/{artifact['task_id']}", msg="模型已发布正式周报")
            if path == "/app/settings":
                name = (form.get("display_name") or "").strip()
                if not name or len(name) > 40:
                    raise ValueError("显示名称不能为空且不能超过 40 个字符")
                STORE.set_setting("display_name", name)
                return self._redirect_query("/app/settings", msg="设置已保存")
            if path == "/app/settings/ai":
                ASSISTANT.save_config(form.get("base_url", ""), form.get("model", ""), form.get("api_key", ""))
                return self._redirect_query("/app/settings/ai", msg="配置已保存；尚未验证")
            if path == "/app/settings/ai/test":
                result = ASSISTANT.test_connection()
                return self._redirect_query("/app/settings/ai", msg=f"连接成功：{result.get('model') or '模型已响应'}")
            if path == "/app/settings/ai/clear":
                ASSISTANT.save_config("", "", clear=True)
                return self._redirect_query("/app/settings/ai", msg="API Key 已删除")
            return self._error_page("路径不存在。", 404)
        except (ValueError, AssistantError, OSError) as exc:
            return self._error_page(str(exc))

    def log_message(self, fmt, *args):
        return


def build_server(port=8080, db=None, data_dir=None, host="127.0.0.1"):
    global STORE, ENGINE, ASSISTANT
    STORE = Store(db, data_dir)
    ENGINE = Engine(STORE)
    ENGINE.recover()
    ASSISTANT = Assistant(STORE)
    server = ThreadingHTTPServer((host, int(port)), Handler)
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(description=domain.TITLE)
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--db", default=None)
    parser.add_argument("--data", default=None)
    args = parser.parse_args(argv)
    server = build_server(args.port, args.db, args.data, args.host)
    print(f"{domain.TITLE} {domain.VERSION} at http://{args.host}:{args.port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
