"""Offline regression for the mathematical family generator and its confirmation gate."""
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hb.config import Config
from hb.execute import compile_program
from hb.judge import Judge
from hb.math_families import family_search


class FamilyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.roles_dir = self.root / "roles"
        self.roles_dir.mkdir()

        def prog(name, source):
            path = self.root / (name + ".py")
            path.write_text(source)
            return compile_program(str(path), str(self.root / "build"), name)

        cfg = Config(llm_hypotheses=2, llm_parallel=2, targeted_seconds=4, workers=2)
        valid = prog("validator", "import sys\na=list(map(int,sys.stdin.read().split()))\nassert 0 < a[0] <= 50 and a[0] == len(a)-1")
        author = prog("author", "input()\nprint(max(map(int,input().split())))")
        candidate = prog("candidate", "input()\nprint(max(list(map(int,input().split()))[:3]))")
        judge = Judge(cfg, "1", author, {"1": candidate}, 1, 128, valid)
        self.h = SimpleNamespace(cfg=cfg, task=SimpleNamespace(id="1"), key=lambda s: "1-" + s, alive={"1"},
                                 judge=judge, log=Mock(), llm=Mock())
        self.results = []
        self.result_lock = threading.Lock()

        def record(sol, inp, verdict, strategy, why):
            with self.result_lock:
                if sol not in self.h.alive:
                    return False
                self.results.append((verdict, inp, strategy))
                self.h.alive.remove(sol)
                return True
        self.h.record = record
        self.roles = SimpleNamespace(h=self.h, dir=str(self.roles_dir), _ctx=lambda *a, **kw: "An array and its maximum.")
        self.judge = judge
        self.env = patch.dict(os.environ, {"HB_DEADLINE": ""})
        self.env.start()
        self.addCleanup(self.env.stop)

    def generator(self, body):
        self.h.llm.chat.return_value = "```python\ndef generate(seed, scale):\n    " + body + "\n```"

    def test_real_rare_wa_reproduced(self):
        self.generator("a = [1] * (4+scale) + [7+seed]\n    return str(len(a))+'\\n'+' '.join(map(str,a))")
        barrier = threading.Barrier(2)
        response = self.h.llm.chat.return_value
        def concurrent_answer(*args, **kwargs):
            barrier.wait(timeout=3)
            return response
        self.h.llm.chat.side_effect = concurrent_answer
        with patch.object(self.judge, "confirm", wraps=self.judge.confirm) as confirm:
            self.assertTrue(family_search(self.roles, "1"))
            self.assertGreaterEqual(confirm.call_count, 1)
        self.assertEqual(len(self.results), 1)
        self.assertEqual(self.results[0][0], "WA")
        self.assertEqual(self.judge.confirm("1", self.results[0][1])[0], "WA")
        calls = self.h.llm.chat.call_args_list
        self.assertEqual(len({c.args[0][-1]["content"] for c in calls}), 2)
        self.assertFalse(list(self.roles_dir.iterdir()))

    def test_invalid_input_and_oversize_never_reach_candidate(self):
        self.generator("return '9\\n1' if scale < 3 else '1234567890' * 40")
        self.judge.max_input_bytes = 64
        self.h.cfg.llm_hypotheses = 1
        with patch.object(self.judge, "verdict", wraps=self.judge.verdict) as verdict:
            self.assertFalse(family_search(self.roles, "1"))
            verdict.assert_not_called()
        self.assertFalse(self.results)
        self.assertFalse(list(self.roles_dir.iterdir()))

    def test_only_confirmed_wa_or_cpu_tle_can_be_saved(self):
        self.generator("return '1\\n3'")
        self.h.cfg.llm_hypotheses = 1
        for first, cpu, final, expected in [
                ("RE", 0.01, None, False), ("TLE", 0.01, "TLE", False),
                ("WA", 0.01, None, False), ("TLE", self.judge.tle_limit + 0.1, "TLE", True)]:
            with self.subTest(first=first, cpu=cpu, final=final):
                self.h.alive = {"1"}
                self.results.clear()
                with patch.object(self.judge, "verdict", return_value=(first, SimpleNamespace(time=cpu))):
                    with patch.object(self.judge, "confirm", return_value=(final, "replay")) as confirm:
                        self.assertEqual(family_search(self.roles, "1"), expected)
                        self.assertEqual(bool(self.results), expected)
                        if first == "RE" or first == "TLE" and cpu < self.judge.tle_limit:
                            confirm.assert_not_called()


if __name__ == "__main__":
    unittest.main()
