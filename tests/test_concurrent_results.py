"""Concurrent WA accounting in a temporary output directory. No models or submissions."""
import json
import os
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hb.hunt import Hunter, State


class AccountingTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)
        self.state = State(tmp.name)

    def hunter(self, task_id):
        judge = Mock(wrongs=[1], tle_limit=1)
        return Hunter(SimpleNamespace(out_dir=self.out, seed=0), None, Mock(), SimpleNamespace(id=task_id),
                      judge, None, None, self.state, "")

    def test_only_first_role_claims_the_result(self):
        h = self.hunter(1)
        h.judge.author_ok.return_value = (b"4", None)
        h.judge.validate.return_value = (True, None)
        h.judge.verdict.return_value = ("WA", None)
        barrier = threading.Barrier(2)
        def confirm(sol, inp):
            barrier.wait(timeout=5)
            return "WA", "wrong sum"
        h.judge.confirm.side_effect = confirm

        def attempt(role):
            return h.try_input(role.encode(), role, [1])
        with ThreadPoolExecutor(2) as workers:
            claims = dict(zip(("first", "second"), workers.map(attempt, ("first", "second"))))

        winner, = [role for role, found in claims.items() if found == {1: "WA"}]
        records = State(self.out).data["hacks"]
        self.assertEqual(list(records), ["1-1"])
        self.assertEqual(records["1-1"]["strategy"], winner)
        self.assertEqual((self.out / "hacks" / "1-1.in").read_bytes(), winner.encode())
        h.log.event.assert_called_once()
        self.assertEqual(h.log.event.call_args.kwargs["strategy"], winner)

    def test_candidate_cannot_mutate_state_while_another_task_saves(self):
        first, second = self.hunter(1), self.hunter(2)
        saving, contending, release = threading.Event(), threading.Event(), threading.Event()
        real_lock = self.state.lock
        class ObservedLock:
            def __enter__(self):
                if real_lock.locked():
                    contending.set()
                real_lock.acquire()
            def __exit__(self, *args):
                real_lock.release()
        self.state.lock = ObservedLock()
        dump = json.dump
        def hold_first_write(data, *args, **kwargs):
            if not saving.is_set():
                saving.set()
                if not release.wait(5):
                    raise TimeoutError("test did not release writer")
            return dump(data, *args, **kwargs)
        with patch("hb.hunt.json.dump", side_effect=hold_first_write), ThreadPoolExecutor(2) as workers:
            writer = workers.submit(first.record, 1, b"a", "WA", "first", "wrong sum")
            try:
                self.assertTrue(saving.wait(5))
                candidate = workers.submit(second.offer_candidate, 1, b"b", 1.0, "second")
                self.assertTrue(contending.wait(5))
                self.assertNotIn("candidates", self.state.data)
            finally:
                release.set()
            self.assertTrue(writer.result())
            candidate.result()
        result = State(self.out).data
        self.assertEqual(list(result["hacks"]), ["1-1"])
        self.assertEqual(list(result["candidates"]), ["2-1"])
        self.assertEqual((self.out / "candidates" / "2-1.in").read_bytes(), b"b")

    def test_checkpoint_failure_can_be_retried(self):
        h = self.hunter(1)
        h.offer_candidate(1, b"old", 1.0, "old")
        replace = os.replace
        def reject_checkpoint(src, dst):
            if dst == self.state.path:
                raise OSError("checkpoint failure")
            return replace(src, dst)
        with patch("hb.hunt.os.replace", side_effect=reject_checkpoint):
            with self.assertRaisesRegex(OSError, "checkpoint failure"):
                h.offer_candidate(1, b"new", 2.0, "new")
            with self.assertRaisesRegex(OSError, "checkpoint failure"):
                h.record(1, b"four", "WA", "sum", "wrong sum")
        self.assertEqual(h.alive, {1})
        self.assertEqual(self.state.data, State(self.out).data)
        self.assertEqual((self.out / "candidates" / "1-1.in").read_bytes(), b"old")
        self.assertFalse((self.out / "hacks" / "1-1.in").exists())
        h.offer_candidate(1, b"new", 2.0, "new")
        self.assertTrue(h.record(1, b"four", "WA", "sum", "wrong sum"))
        self.assertEqual((self.out / "candidates" / "1-1.in").read_bytes(), b"new")
        self.assertEqual(State(self.out).data["hacks"]["1-1"]["strategy"], "sum")


if __name__ == "__main__":
    unittest.main()
