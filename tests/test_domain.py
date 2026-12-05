import unittest
from app import domain


class RunHarborTest(unittest.TestCase):
    def test_runs_to_completion(self):
        result = domain.create({"task": "t", "steps": "a\nb", "checkpoint_every": "1"})
        first = domain.act({"result": result}, "advance", {})
        second = domain.act({"result": first}, "advance", {})
        self.assertEqual(second["status"], "completed")
        self.assertEqual(len(second["checkpoints"]), 2)

    def test_resume_from_last_checkpoint(self):
        result = domain.create({"task": "t", "steps": "a\nb\nc", "checkpoint_every": "1"})
        first = domain.act({"result": result}, "advance", {})
        resumed = domain.act({"result": first}, "resume", {})
        self.assertEqual(resumed["cursor"], 1)
        self.assertEqual(resumed["status"], "running")
