"""Subprocess crash helper for artifact publication recovery tests."""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.adapters.sqlite_store import Store


def main() -> None:
    mode, db, data, run_id, idx, token, cursor, name, staging, sha = sys.argv[1:]
    store = Store(db, data)
    descriptor = {"name": name, "staging_path": staging, "bytes": Path(staging).stat().st_size, "sha256": sha}
    if mode == "publish":
        original = Store._publish_artifacts

        def crash_after_publish(self, *args, **kwargs):
            original(self, *args, **kwargs)
            os._exit(17)

        Store._publish_artifacts = crash_after_publish
    elif mode == "commit":
        def crash_before_cleanup(self, *args, **kwargs):
            os._exit(18)

        Store.cleanup_run_storage = crash_before_cleanup
    else:
        raise SystemExit(f"unknown mode: {mode}")
    store.finish_step(run_id, int(idx), token, int(cursor), 1, {"artifacts": [name]}, [descriptor])


if __name__ == "__main__":
    main()
