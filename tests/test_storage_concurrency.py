import hashlib
import tempfile
import threading
import time
import unittest
from pathlib import Path

from app.adapters.sqlite_store import Store


class _PausingStore(Store):
    """Pause finish_step after its object write and row insert, before commit."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.after_publish = threading.Event()
        self.release_publish = threading.Event()

    def _publish_artifacts(self, conn, run, step_index, token, artifacts):
        published = super()._publish_artifacts(conn, run, step_index, token, artifacts)
        self.after_publish.set()
        if not self.release_publish.wait(5):
            raise TimeoutError("publish barrier timed out")
        return published


class StorageConcurrencyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "app.db"
        self.data = Path(self.tmp.name) / "artifacts"
        self.store = Store(self.db, self.data)

    def tearDown(self):
        self.tmp.cleanup()

    def _task_and_run(self):
        task = self.store.create_task("t", ["a"], 1)
        run = self.store.create_run(task["id"])
        return task, run

    def _stage(self, run_id, token, name, content):
        path = self.data / run_id / ".staging" / token / f"0-{name}"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return {
            "name": name,
            "staging_path": str(path),
            "bytes": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
        }

    def test_cleanup_after_snapshot_cannot_delete_later_publish(self):
        task, run = self._task_and_run()
        self.store.publish_generated_artifact(task["id"], run["id"], 900, "ai-summary.md", b"v1")
        snapshot_ready = threading.Event()
        release_cleanup = threading.Event()
        cleanup_errors = []
        publish_errors = []
        publish_finished = threading.Event()

        def cleanup():
            try:
                self.store.cleanup_run_storage(
                    run["id"],
                    after_snapshot=lambda: (snapshot_ready.set(), release_cleanup.wait(5)),
                )
            except Exception as exc:  # noqa: BLE001 - asserted below
                cleanup_errors.append(exc)

        def publish():
            try:
                self.store.publish_generated_artifact(task["id"], run["id"], 900, "ai-summary.md", b"v2")
                self.store.cleanup_run_storage(run["id"])
            except Exception as exc:  # noqa: BLE001 - asserted below
                publish_errors.append(exc)
            finally:
                publish_finished.set()

        cleaner = threading.Thread(target=cleanup)
        cleaner.start()
        self.assertTrue(snapshot_ready.wait(5))
        publisher = threading.Thread(target=publish)
        publisher.start()
        time.sleep(0.2)
        self.assertFalse(publish_finished.is_set(), "publish must wait for the cleanup transaction")
        release_cleanup.set()
        cleaner.join(5)
        publisher.join(5)
        self.assertFalse(cleaner.is_alive() or publisher.is_alive())
        self.assertEqual(cleanup_errors, [])
        self.assertEqual(publish_errors, [])
        artifact = self.store.artifact_for_step(run["id"], 900, "ai-summary.md")
        self.assertEqual(Path(artifact["path"]).read_bytes(), b"v2")
        self.assertEqual(artifact["sha256"], hashlib.sha256(b"v2").hexdigest())

    def test_publish_before_commit_cannot_be_deleted_by_cleanup(self):
        pausing = _PausingStore(self.db, self.data)
        _task, run = self._task_and_run()
        claimed = pausing.claim_run(run["id"])
        pausing.start_step(run["id"], 0, claimed["lease_token"])
        staged = self._stage(run["id"], claimed["lease_token"], "data.json", b'{"v": 1}')
        finish_errors = []
        cleanup_errors = []
        cleanup_finished = threading.Event()

        def finish():
            try:
                pausing.finish_step(
                    run["id"], 0, claimed["lease_token"], 1, 1,
                    {"artifacts": ["data.json"]}, [staged],
                )
            except Exception as exc:  # noqa: BLE001 - asserted below
                finish_errors.append(exc)

        def cleanup():
            try:
                pausing.cleanup_run_storage(run["id"])
            except Exception as exc:  # noqa: BLE001 - asserted below
                cleanup_errors.append(exc)
            finally:
                cleanup_finished.set()

        finisher = threading.Thread(target=finish)
        finisher.start()
        self.assertTrue(pausing.after_publish.wait(5))
        cleaner = threading.Thread(target=cleanup)
        cleaner.start()
        time.sleep(0.2)
        self.assertFalse(cleanup_finished.is_set(), "cleanup must wait for the publish transaction")
        pausing.release_publish.set()
        finisher.join(5)
        cleaner.join(5)
        self.assertFalse(finisher.is_alive() or cleaner.is_alive())
        self.assertEqual(finish_errors, [])
        self.assertEqual(cleanup_errors, [])
        artifact = pausing.artifact_for_step(run["id"], 0, "data.json")
        self.assertEqual(Path(artifact["path"]).read_bytes(), b'{"v": 1}')
        self.assertTrue(Path(artifact["path"]).exists())

    def test_two_ai_summary_writers_leave_one_valid_object(self):
        task, run = self._task_and_run()
        self.store.publish_generated_artifact(task["id"], run["id"], 900, "ai-summary.md", b"v1")
        barrier = threading.Barrier(2)
        errors = []

        def write(payload):
            try:
                barrier.wait(5)
                self.store.publish_generated_artifact(task["id"], run["id"], 900, "ai-summary.md", payload)
                self.store.cleanup_run_storage(run["id"])
            except Exception as exc:  # noqa: BLE001 - asserted below
                errors.append(exc)

        threads = [threading.Thread(target=write, args=(b"v2",)), threading.Thread(target=write, args=(b"v3",))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(errors, [])
        artifact = self.store.artifact_for_step(run["id"], 900, "ai-summary.md")
        raw = Path(artifact["path"]).read_bytes()
        self.assertIn(raw, (b"v2", b"v3"))
        self.assertEqual(artifact["sha256"], hashlib.sha256(raw).hexdigest())
        objects = list((self.data / run["id"] / "objects").glob("*"))
        self.assertEqual(len(objects), 1)
        self.assertEqual(objects[0].read_bytes(), raw)


if __name__ == "__main__":
    unittest.main()
