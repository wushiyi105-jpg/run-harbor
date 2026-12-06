"""Command line entry points."""

from __future__ import annotations

import argparse
import json
import sys

from . import domain
from .adapters.sqlite_store import Store
from .engine import Engine


def _print(value):
    print(json.dumps(value, ensure_ascii=False, indent=2))


def main(argv=None):
    parser = argparse.ArgumentParser(description=domain.TITLE)
    parser.add_argument("--db", default=None)
    parser.add_argument("--data", default=None)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("demo", help="run the built-in weekly-report flow end to end")
    sub.add_parser("list", help="list tasks and runs")
    worker = sub.add_parser("worker", help="advance one queued/running run by one step")
    worker.add_argument("--run", default=None)
    worker.add_argument("--all", action="store_true", help="advance every active run once")
    serve = sub.add_parser("serve", help="start the local workbench")
    serve.add_argument("--port", type=int, default=8080)
    serve.add_argument("--host", default="127.0.0.1")
    create = sub.add_parser("create", help="create a task without opening the browser")
    create.add_argument("--name", required=True)
    create.add_argument("--steps", default="拉取周报数据\n生成摘要\n导出周报")
    create.add_argument("--checkpoint-every", type=int, default=1)
    create.add_argument("--run", action="store_true", help="create a queued run immediately")
    args = parser.parse_args(argv)

    if args.command == "demo":
        store = Store(args.db, args.data)
        task = store.create_task("批量生成周报（演示）", ["拉取周报数据", "生成摘要", "导出周报"], 1)
        run = store.create_run(task["id"])
        finished = Engine(store).advance_to_end(run["id"])
        _print(
            {
                "task": store.get_task(task["id"]),
                "run": finished,
                "steps": store.get_steps(run["id"]),
                "checkpoints": store.get_checkpoints(run["id"]),
                "artifacts": store.list_artifacts(run_id=run["id"]),
            }
        )
        return 0
    if args.command == "list":
        store = Store(args.db, args.data)
        _print({"tasks": store.list_tasks(), "runs": store.list_runs()})
        return 0
    if args.command == "create":
        data = domain.validate_task({"name": args.name, "steps": args.steps, "checkpoint_every": args.checkpoint_every})
        store = Store(args.db, args.data)
        task = store.create_task(data["name"], data["steps"], data["checkpoint_every"])
        run = store.create_run(task["id"]) if args.run else None
        _print({"task": task, "run": run})
        return 0
    if args.command == "worker":
        store = Store(args.db, args.data)
        engine = Engine(store)
        if args.run:
            run = store.get_run(args.run)
            _print(engine.advance(run["id"]))
            return 0
        runs = [item for item in store.list_runs() if item["status"] in domain.ACTIVE_RUN_STATUSES]
        if not runs:
            print("没有活动运行", file=sys.stderr)
            return 1
        for run in runs if args.all else runs[:1]:
            _print(engine.advance(run["id"]))
        return 0
    from .server import main as serve_main

    serve_main(["--port", str(args.port), "--host", args.host] + (["--db", args.db] if args.db else []) + (["--data", args.data] if args.data else []))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

