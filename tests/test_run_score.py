"""Exercise the scorecard on a partial run with stale artifacts and duplicate snapshot logs."""
import json
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path


TOOL = Path(__file__).resolve().parents[1] / "tools" / "run_score.py"


class RunScoreTest(unittest.TestCase):
    def test_corrupt_deflate_member_does_not_hide_local_score(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            task = root / "tasks_input" / "1"
            task.mkdir(parents=True)
            (task / "task.json").write_text(json.dumps({"statement": "s", "correct": "c", "wrong": {"1": "w"}}))
            (root / "final").mkdir()
            result = root / "final" / "hacks.zip"
            with zipfile.ZipFile(result, "w", zipfile.ZIP_DEFLATED) as archive:
                archive.writestr("1-1.in", b"123456" * 30)
            data = bytearray(result.read_bytes())
            name_size, extra_size = struct.unpack_from("<HH", data, 26)
            data[30 + name_size + extra_size] |= 7  # invalid DEFLATE block type
            result.write_bytes(data)
            score = subprocess.run([sys.executable, "-B", "-I", str(TOOL), str(root)],
                                   capture_output=True, check=True, text=True)
            self.assertIn("TOTAL 1", score.stdout)
            self.assertIn("Current ZIP: unavailable", score.stdout)
            self.assertIn("Cannot read", score.stderr)

    def test_incomplete_run_and_submission_identity(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            task = root / "tasks_input" / "1"
            task.mkdir(parents=True)
            (task / "task.json").write_text(json.dumps({
                "statement": "s", "correct": "c", "wrong": {i: str(i) for i in range(1, 6)}}))
            out = root / "out_1"
            (out / "hacks").mkdir(parents=True)
            record = {"size": 2, "strategy": "sample", "verdict": "WA", "info": "wrong answer"}
            hacks = {"1-1": dict(record, verified=True), "1-2": dict(record, verified=False),
                     "1-3": record, "1-4": dict(record, size=10)}
            for key in hacks:
                (out / "hacks" / (key + ".in")).write_bytes(b"A\n")
            (out / "state.json").write_text(json.dumps({"hacks": hacks}))
            (out / "verify.json").write_text('{"1-3":{"stable":true}}')
            events = [{"kind": "llm", "tokens_in": 20, "tokens_out": 5},
                      {"kind": "llm_retry"}, {"kind": "math_review", "stage": "propose"},
                      {"kind": "math_review", "stage": "review"}]
            log = "\n".join(map(json.dumps, events)) + "\n" + "{unfinished"
            for path in [out, root / "snap" / "out_1", root / "out_inspect"]:
                path.mkdir(parents=True, exist_ok=True)
                (path / "log.jsonl").write_text(log)
            final = root / "final"
            archives = final / "submissions"
            archives.mkdir(parents=True)
            saved = archives / "earlier.zip"
            for name, data in [(saved, b"B\n"), (final / "hacks.zip", b"A\n")]:
                with zipfile.ZipFile(name, "w") as z:
                    z.writestr("1-1.in", data)
            (final / "final_server_results.json").write_text('{"1-1": "HACKED"}')
            report = (f'server_submit {{"zip": "{saved}", "keys": ["1-1"], "submission_id": "id"}}\n'
                      'server_result {"submission_id": "id", "results": {"1-1": "HACKED"}}\n'
                      'SERVER RESULTS (team status):\n  1-1 HACKED local=WA\n')
            (root / "submit_t42.txt").write_text(report)

            def score():
                return subprocess.run([sys.executable, "-B", "-I", str(TOOL), str(root)],
                                      capture_output=True, check=True, text=True)

            first = score()
            self.assertIn("TOTAL 5 3 1 1 1 1 1 1 20 5 1\n", first.stdout)
            self.assertIn("Current ZIP: 1/5", first.stdout)
            self.assertIn("Server JSON: HACKED 1/5", first.stdout)
            self.assertIn("Could not tie", first.stdout)
            self.assertIn("1 unreadable", first.stderr)
            with zipfile.ZipFile(saved, "w", zipfile.ZIP_DEFLATED) as z:
                z.writestr("1-1.in", b"A\n")
            self.assertIn("submit_t42.txt, earlier.zip, submission id", score().stdout)


if __name__ == "__main__":
    unittest.main()
