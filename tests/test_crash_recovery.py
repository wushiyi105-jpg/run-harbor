import hashlib
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from app.adapters.sqlite_store import Store


class CrashRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "app.db"
        self.data = Path(self.tmp.name) / "artifacts"
        self.store = Store(self.db, self.data)

    def tearDown(self):
        self.tmp.cleanup()

    def _run_with_old_artifact(self):
        task = self.store.create_task("t", ["a"], 1)
        run = self.store.create_run(task["id"])
        first = self.store.claim_run(run["id"])
        self.store.start_step(run["id"], 0, first["lease_token"])
        old = self._stage(run["id"], first["lease_token"], 0, "data.json", b'{"version": 1}')
        self.store.finish_step(run["id"], 0, first["lease_token"], 1, 1, {"artifacts": ["data.json"]}, [old])
        old = self.store.list_artifacts(run_id=run["id"])[0]
        token = "retry-token"
        with sqlite3.connect(self.db) as conn:
            conn.execute(
                "UPDATE runs SET status='running', cursor=0, lease_token=?, lease_until='2999-01-01T00:00:00+00:00',"
                " finished_at=NULL, last_error=NULL WHERE id=?",
                (token, run["id"]),
            )
            conn.execute(
                "UPDATE run_steps SET status='running', lease_token=?, finished_at=NULL, output=NULL"
                " WHERE run_id=? AND idx=0",
                (token, run["id"]),
            )
            conn.execute("UPDATE tasks SET status='running' WHERE id=?", (task["id"],))
        return run, token, old

    def _stage(self, run_id, token, idx, name, content):
        path = self.data / run_id / ".staging" / token / f"{idx}-{name}"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return {
            "name": name,
            "staging_path": str(path),
            "bytes": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
        }

    def _crash(self, mode, run_id, token, idx, cursor, item):
        root = Path(__file__).resolve().parents[1]
        env = os.environ.copy()
        env["PYTHONPATH"] = str(root)
        proc = subprocess.run(
            [
                sys.executable,
                str(root / "tests" / "crash_worker.py"),
                mode,
                str(self.db),
                str(self.data),
                run_id,
                str(idx),
                token,
                str(cursor),
                item["name"],
                item["staging_path"],
                item["sha256"],
            ],
            cwd=root,
            check=False,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertIn(proc.returncode, (17, 18), proc.stderr)
        return proc

    def _expire_lease(self, run_id):
        with sqlite3.connect(self.db) as conn:
            conn.execute("UPDATE runs SET lease_until='2000-01-01T00:00:00+00:00' WHERE id=?", (run_id,))

    def test_crash_after_file_replace_before_commit_keeps_old_artifact(self):
        run, token, old = self._run_with_old_artifact()
        new = self._stage(run["id"], token, 0, "data.json", b'{"version": 2}')
        self._crash("publish", run["id"], token, 0, 1, new)

        restarted = Store(self.db, self.data)
        self.assertEqual(len(restarted.list_artifacts(run_id=run["id"])), 1)
        current = restarted.list_artifacts(run_id=run["id"])[0]
        self.assertEqual(current["path"], old["path"])
        self.assertEqual(current["sha256"], old["sha256"])
        self.assertEqual(Path(current["path"]).read_bytes(), b'{"version": 1}')
        self.assertFalse(Path(new["staging_path"]).exists())

        self._expire_lease(run["id"])
        claimed = restarted.claim_run(run["id"])
        self.assertEqual(claimed["status"], "running")
        self.assertEqual(restarted.get_steps(run["id"])[0]["status"], "pending")
        self.assertEqual(restarted.list_artifacts(run_id=run["id"])[0]["path"], old["path"])
        self.assertEqual(list((self.data / run["id"] / ".staging").glob("*")), [])
        objects = list((self.data / run["id"] / "objects").glob("*"))
        self.assertEqual(len(objects), 1)
        self.assertTrue(Path(current["path"]).exists())

        restarted.cleanup_run_storage(run["id"])
        restarted.cleanup_run_storage(run["id"])
        self.assertEqual(restarted.list_artifacts(run_id=run["id"])[0]["sha256"], old["sha256"])

    def test_crash_after_commit_before_cleanup_keeps_new_artifact_and_sweeps_old_object(self):
        run, token, old = self._run_with_old_artifact()
        new = self._stage(run["id"], token, 0, "data.json", b'{"version": 2}')
        self._crash("commit", run["id"], token, 0, 1, new)

        restarted = Store(self.db, self.data)
        self.assertEqual(restarted.get_run(run["id"])["status"], "completed")
        artifacts = restarted.list_artifacts(run_id=run["id"])
        self.assertEqual(len(artifacts), 1)
        current = artifacts[0]
        self.assertEqual(current["sha256"], hashlib.sha256(b'{"version": 2}').hexdigest())
        self.assertEqual(Path(current["path"]).read_bytes(), b'{"version": 2}')
        self.assertNotEqual(current["path"], old["path"])
        self.assertTrue(Path(old["path"]).exists())

        restarted.cleanup_run_storage(run["id"])
        restarted.cleanup_run_storage(run["id"])
        self.assertFalse(Path(old["path"]).exists())
        self.assertTrue(Path(current["path"]).exists())
        self.assertEqual(restarted.list_artifacts(run_id=run["id"])[0]["sha256"], current["sha256"])
        self.assertEqual(list((self.data / run["id"] / ".staging").glob("*")), [])


if __name__ == "__main__":
    unittest.main()
