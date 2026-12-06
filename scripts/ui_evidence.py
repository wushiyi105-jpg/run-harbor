"""Capture real Chromium evidence for Run Harbor.

The script starts the same stdlib server used by the product, drives the pages
with Playwright, downloads the real artifacts, and writes a hash manifest.
It intentionally does not call any external model endpoint.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import struct
import tempfile
import threading
from pathlib import Path

from playwright.sync_api import sync_playwright

from app import server


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def png_size(path: Path):
    raw = path.read_bytes()
    if raw[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    return struct.unpack(">II", raw[16:24])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="artifacts/ui-evidence")
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    temp = tempfile.TemporaryDirectory()
    db = Path(temp.name) / "app.db"
    data = Path(temp.name) / "artifacts"
    httpd = server.build_server(0, db, data)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    shots = []

    def shot(page, name, path="/app", width=1280, height=900, full_page=True):
        page.set_viewport_size({"width": width, "height": height})
        page.goto(base + path)
        page.wait_for_load_state("networkidle")
        target = out / name
        page.screenshot(path=str(target), full_page=full_page)
        size = png_size(target)
        shots.append(
            {
                "file": name,
                "path": path,
                "viewport": f"{width}x{height}",
                "pixels": f"{size[0]}x{size[1]}" if size else "",
                "bytes": target.stat().st_size,
                "sha256": sha256(target),
            }
        )

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            context = browser.new_context(accept_downloads=True)
            page = context.new_page()

            # 1. Empty and first-use workbench.
            shot(page, "01-workbench-empty-1280.png", "/app", 1280)
            shot(page, "02-new-task-768.png", "/app/tasks/new", 768)

            # 2. Drive the main weekly-report flow through the form and buttons.
            page.set_viewport_size({"width": 1280, "height": 900})
            page.goto(base + "/app/tasks/new")
            page.fill('input[name="name"]', "第三季度周报批处理")
            page.fill('textarea[name="steps"]', "拉取周报数据\n生成摘要\n导出周报")
            page.fill('input[name="checkpoint_every"]', "1")
            page.get_by_role("button", name="保存任务").click()
            page.wait_for_load_state("networkidle")
            task_id = page.url.rstrip("/").split("/")[-1]
            page.get_by_role("button", name="新建运行").click()
            page.wait_for_load_state("networkidle")
            run_id = page.url.rstrip("/").split("/")[-1]
            for _ in range(3):
                page.get_by_role("button", name="推进下一步").click()
                page.wait_for_load_state("networkidle")
            assert "已完成" in page.locator("body").inner_text()
            shot(page, "03-run-completed-1280.png", f"/app/runs/{run_id}", 1280)
            shot(page, "04-task-completed-390.png", f"/app/tasks/{task_id}", 390)
            shot(page, "05-workbench-1280.png", "/app", 1280)
            shot(page, "06-workbench-390.png", "/app", 390)
            shot(page, "07-workbench-360.png", "/app", 360)
            shot(page, "08-workbench-768.png", "/app", 768)

            # 3. Download a real artifact and the task ZIP.
            page.set_viewport_size({"width": 1280, "height": 900})
            page.goto(base + f"/app/tasks/{task_id}")
            with page.expect_download() as download_info:
                page.get_by_role("link", name="weekly-data.json").click()
            download = download_info.value
            artifact_path = out / "weekly-data.json"
            download.save_as(str(artifact_path))
            with page.expect_download() as zip_info:
                page.get_by_role("link", name="下载全部 ZIP").click()
            zip_download = zip_info.value
            zip_path = out / "weekly-report.zip"
            zip_download.save_as(str(zip_path))

            # 4. Profile persistence and model settings.
            page.goto(base + "/app/settings")
            page.fill('input[name="display_name"]', "港口值班员")
            page.get_by_role("button", name="保存").click()
            page.wait_for_load_state("networkidle")
            assert "设置已保存" in page.locator("body").inner_text()
            shot(page, "09-settings-1280.png", "/app/settings", 1280)
            shot(page, "10-settings-390.png", "/app/settings", 390)

            # 5. Local AI result (no key, no outbound request).
            page.goto(base + f"/app/assistant?task_id={task_id}&capability=judge")
            page.locator("form[action='/app/assistant/prepare'] button").click()
            page.wait_for_load_state("networkidle")
            assert "local_rules_v1" in page.locator("body").inner_text()
            shot(page, "11-assistant-local-1280.png", f"/app/assistant?task_id={task_id}&capability=judge", 1280)
            shot(page, "12-assistant-local-390.png", f"/app/assistant?task_id={task_id}&capability=judge", 390)

            # 6. Save a fake BYOK config and stop at the send-confirmation page.
            page.goto(base + "/app/settings/ai")
            page.fill('input[name="base_url"]', "https://model.invalid/v1")
            page.fill('input[name="model"]', "demo-model")
            page.fill('input[name="api_key"]', "demo-not-a-real-key")
            page.get_by_role("button", name="保存配置").click()
            page.wait_for_load_state("networkidle")
            shot(page, "13-ai-settings-1280.png", "/app/settings/ai", 1280)
            page.goto(base + f"/app/assistant?task_id={task_id}&capability=judge")
            page.locator("form[action='/app/assistant/prepare'] button").click()
            page.wait_for_load_state("networkidle")
            assert "确认这次外发" in page.locator("body").inner_text()
            pending_id = page.url.split("pending=")[-1].split("&")[0]
            shot(page, "14-send-confirmation-1280.png", f"/app/assistant?task_id={task_id}&pending={pending_id}&capability=judge", 1280)

            # 7. Failure state from a real missing-data step.
            page.goto(base + "/app/tasks/new")
            page.fill('input[name="name"]', "缺少数据步骤的周报")
            page.fill('textarea[name="steps"]', "生成摘要")
            page.fill('input[name="checkpoint_every"]', "1")
            page.get_by_role("button", name="保存任务").click()
            page.wait_for_load_state("networkidle")
            failed_task = page.url.rstrip("/").split("/")[-1]
            page.get_by_role("button", name="新建运行").click()
            page.wait_for_load_state("networkidle")
            failed_run = page.url.rstrip("/").split("/")[-1]
            page.get_by_role("button", name="推进下一步").click()
            page.wait_for_load_state("networkidle")
            shot(page, "15-task-failed-1280.png", f"/app/tasks/{failed_task}", 1280)

            # 8. Interrupt a real run, recover from checkpoint, finish.
            page.goto(base + "/app/tasks/new")
            page.fill('input[name="name"]', "港区周报恢复演练")
            page.fill('textarea[name="steps"]', "拉取周报数据\n生成摘要\n导出周报")
            page.fill('input[name="checkpoint_every"]', "1")
            page.get_by_role("button", name="保存任务").click()
            page.wait_for_load_state("networkidle")
            recovered_task = page.url.rstrip("/").split("/")[-1]
            page.get_by_role("button", name="新建运行").click()
            page.wait_for_load_state("networkidle")
            recovered_run = page.url.rstrip("/").split("/")[-1]
            page.get_by_role("button", name="推进下一步").click()
            page.wait_for_load_state("networkidle")
            with sqlite3.connect(db) as conn:
                conn.execute(
                    "UPDATE runs SET status='running', lease_until='2000-01-01T00:00:00+00:00', lease_token='stale-token' WHERE id=?",
                    (recovered_run,),
                )
                conn.execute(
                    "UPDATE run_steps SET status='running', lease_token='stale-token' WHERE run_id=? AND idx=1",
                    (recovered_run,),
                )
            server.ENGINE.recover()
            page.goto(base + f"/app/tasks/{recovered_task}")
            assert "已中断" in page.locator("body").inner_text()
            shot(page, "16-task-interrupted-390.png", f"/app/tasks/{recovered_task}", 390)
            page.get_by_role("button", name="从检查点恢复").click()
            page.wait_for_load_state("networkidle")
            for _ in range(2):
                page.get_by_role("button", name="推进下一步").click()
                page.wait_for_load_state("networkidle")
            assert "已完成" in page.locator("body").inner_text()
            shot(page, "17-recovered-completed-1280.png", f"/app/tasks/{recovered_task}", 1280)

            browser.close()

        manifest = {
            "product": "run-harbor",
            "version": "0.2.1",
            "generated_at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(timespec="seconds"),
            "task_id": task_id,
            "run_id": run_id,
            "failed_task_id": failed_task,
            "failed_run_id": failed_run,
            "recovered_task_id": recovered_task,
            "recovered_run_id": recovered_run,
            "pending_confirmation_id": pending_id,
            "model_sent": False,
            "downloads": {
                "weekly-data.json": {"bytes": artifact_path.stat().st_size, "sha256": sha256(artifact_path)},
                "weekly-report.zip": {"bytes": zip_path.stat().st_size, "sha256": sha256(zip_path)},
            },
            "screens": shots,
            "screen_reader_tested": False,
            "wcag_full_audit": False,
        }
        (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"screens": len(shots), "task": task_id, "run": run_id}, ensure_ascii=False))
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=3)
        temp.cleanup()


if __name__ == "__main__":
    main()
