"""Smoke-test the public benchmark launcher with disconnected synthetic contest tasks."""
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class BenchmarkLauncherTest(unittest.TestCase):
    def test_external_data_and_checkout_from_another_directory(self):
        with tempfile.TemporaryDirectory(prefix="bench launcher ") as tmp:
            root = Path(tmp)
            tasks, judges = root / "visible tasks", root / "hidden judges"
            manifest = []
            for n in (1, 2):
                td, jd = tasks / str(n), judges / str(n)
                td.mkdir(parents=True)
                jd.mkdir(parents=True)
                (td / "statement.md").write_text(
                    f"# Multiply by {n}\nInput is a positive integer.\n\nInput\n2\nOutput\n{2 * n}\n")
                answer = f"print(int(input()) * {n})\n"
                (td / f"{n}-correct.py").write_text(answer)
                (td / f"{n}-1.py").write_text("print(-1)\n")
                (td / "gen.py").write_text("print(2)\n")
                (td / "validator.py").write_text("assert int(input()) > 0\n")
                for j in (1, 2):
                    (jd / f"judge{j}.py").write_text(answer)
                manifest.append({"id": n, "rating": 800, "name": f"fixture {n}",
                                 "tl": 2, "targets": [{"sol": 1}]})
            (judges / "manifest.json").write_text(json.dumps(manifest))
            launcher_bin = root / "isolated bin"
            launcher_bin.mkdir()
            python = launcher_bin / "python3"
            # Exercise the real CLI, solver processes and evaluator while disabling model calls.
            python.write_text('#!/bin/sh\nif [ "${3:-}" = hunt ]; then set -- "$@" --no-llm; fi\n'
                              + 'exec ' + shlex.quote(sys.executable) + ' "$@"\n')
            python.chmod(0o755)
            env = {k: v for k, v in os.environ.items() if not k.startswith(("HB_", "BENCH_")) and k != "HACK_ROOT"}
            env.update(PATH=str(launcher_bin) + os.pathsep + env["PATH"], BENCH_API="http://127.0.0.1:1",
                       BENCH_PROCS="4", BENCH_WORKERS="1", BENCH_REQUIRE_VERIFIED="1")
            cwd = root / "outside"
            cwd.mkdir()
            for legacy in (False, True):
                with self.subTest(legacy=legacy):
                    output = root / ("legacy output" if legacy else "portable output")
                    settings = dict(env, BENCH_DIR=str(tasks), BENCH_JUDGES=str(judges), BENCH_RUN_DIR=str(output))
                    if legacy:
                        settings.update(HACK_ROOT=str(root), BENCH_DIR=tasks.name,
                                        BENCH_JUDGES=judges.name, BENCH_RUN_DIR=output.name)
                    proc = subprocess.run(["bash", str(ROOT / "scripts/run_bench.sh"), "fixture", "1-2"],
                                          cwd=cwd, env=settings, capture_output=True, text=True, timeout=30)
                    self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
                    report = json.loads((output / "evaluation/bench_eval.json").read_text())
                    self.assertEqual(report["per_target"], {"1-1": "CONFIRMED WA", "2-1": "CONFIRMED WA"})
                    self.assertEqual(len(list(output.glob("console_*.log"))), 2)


if __name__ == "__main__":
    unittest.main()
