"""Independent synthetic fixtures for the benchmark evaluator. Run with python3 tests/test_bench_eval.py."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "bench_eval.py"


class BenchEvalTest(unittest.TestCase):
    def test_exact_ids_verified_sources_and_repeatability(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bench, judge, out = (root / s for s in ("public", "judges", "out"))
            (out / "hacks").mkdir(parents=True)
            tasks, hacks = [], {}

            def add(tid, simulations, judges=("print(4)", "print(4)")):
                tid = str(tid)
                task_dir, judge_dir = bench / tid, judge / tid
                task_dir.mkdir(parents=True)
                judge_dir.mkdir(parents=True)
                (task_dir / f"{tid}-correct.py").write_text("print(4)")
                for i, code in enumerate(judges, 1):
                    (judge_dir / f"judge{i}.py").write_text(code)
                targets = []
                for i, (ext, code, verification) in enumerate(simulations, 1):
                    key = f"{tid}-{i}"
                    (task_dir / f"{key}.{ext}").write_text(code)
                    (out / "hacks" / f"{key}.in").write_text("2 2\n")
                    hacks[key] = {"verified": verification} if verification is not None else {}
                    targets.append({"sol": str(i)})
                tasks.append({"id": tid, "name": "sum", "rating": 1, "tl": .1, "targets": targets})

            wrong = ("py", "print(5)", True)
            nondeterministic = ("from pathlib import Path\np = Path(__file__).with_suffix('.flag')\n"
                                "print(5 if p.exists() else 4)\np.touch()")
            add(11, [wrong, ("py", "print(4)", True), ("py", "raise SystemExit(1)", True),
                     ("py", "print(5)", None), ("py", "print(5)", False), ("py", nondeterministic, True),
                     ("cpp", "this does not compile", True), ("py", "if %%%:", True),
                     ("txt", "print(5)", True), ("py", "import time; time.sleep(3)", True)])
            add(12, [wrong])  # excluded by exact ID selection
            add(35, [wrong], judges=("print(4)",))
            add(36, [wrong], judges=("print(4)", nondeterministic))
            add(38, [wrong], judges=("print(4)", "raise SystemExit(1)"))
            add(39, [wrong], judges=("print(4)", "print(99)"))

            (judge / "manifest.json").write_text(json.dumps(tasks))
            (out / "state.json").write_text(json.dumps({"hacks": hacks}))
            def evaluate(ids, strict):
                env = dict(os.environ, BENCH_IDS=ids, BENCH_RANGE="12-12",
                           BENCH_REQUIRE_VERIFIED="1" if strict else "0")
                subprocess.run([sys.executable, "-I", SCRIPT, bench, judge, out], env=env,
                               check=True, capture_output=True, timeout=30)
                return json.loads((out / "bench_eval.json").read_text())

            report = evaluate("11,35,36,38,39", True)
            self.assertEqual(report["task_ids"], ["11", "35", "36", "38", "39"])
            self.assertEqual(report["targets"], 14)
            self.assertEqual(report["confirmed"], 2)
            self.assertEqual(report["tle"], 1)
            status = report["per_target"]
            self.assertEqual(status["11-1"], "CONFIRMED WA")
            self.assertEqual(status["11-2"], "NOT REPRODUCED")
            self.assertEqual(status["11-3"], "CONFIRMED RE")
            self.assertTrue(status["11-4"].startswith("not found"))
            self.assertIn("local verification failed", status["11-5"])
            self.assertEqual(status["11-6"], "UNSTABLE (target)")
            for key in ("11-7", "11-8", "11-9"):
                self.assertTrue(status[key].startswith("EVAL_ERROR"))
                self.assertIn("COMPILE_ERROR", status[key])
            self.assertTrue(status["11-10"].startswith("TLE"))
            self.assertIn("two independent", status["35-1"])
            self.assertTrue(status["36-1"].startswith("UNSTABLE"))
            self.assertTrue(status["38-1"].startswith("JUDGE_ERROR"))
            self.assertTrue(status["39-1"].startswith("INVALID?"))
            self.assertEqual(evaluate("35", False)["per_target"]["35-1"], "CONFIRMED WA")


if __name__ == "__main__":
    unittest.main()
