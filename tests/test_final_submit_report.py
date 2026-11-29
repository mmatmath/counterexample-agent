"""Offline checks for the report, manifest and ZIP written by final_submit.py."""
import json
import signal
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path


TOOL = Path(__file__).resolve().parents[1] / "tools" / "final_submit.py"


class FinalSubmitReport(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.dest = self.root / "final"

    def write_input(self, source, slot, key, data):
        folder = self.root / source / slot
        folder.mkdir(parents=True, exist_ok=True)
        (folder / (key + ".in")).write_bytes(data)
        if slot == "candidates":
            return {"ratio": 0.6, "local_time": 1.2, "size": len(data), "strategy": "sample"}
        return {"verdict": "WA", "info": "wrong answer", "strategy": "sample", "size": len(data)}

    def state(self, name, hacks, candidates=None):
        (self.root / name / "state.json").write_text(json.dumps({"hacks": hacks, "candidates": candidates or {}}))

    def pack(self, *sources, tasks=None):
        args = [sys.executable, "-B", "-I", str(TOOL), str(self.dest), *(str(self.root / s) for s in sources), "--dry"]
        if tasks:
            args.extend(["--tasks", str(tasks)])
        p = subprocess.run(args, check=True, capture_output=True, text=True)
        manifest = json.loads((self.dest / "final_hacks.json").read_text())
        with zipfile.ZipFile(self.dest / "hacks.zip") as archive:
            self.assertEqual(set(archive.namelist()), {k + ".in" for k in manifest})
        return manifest, p.stdout, p.stderr

    def test_confirmation_and_corruption(self):
        early = {f"1-{i}": self.write_input("early", "hacks", f"1-{i}", b"123\n") for i in range(1, 7)}
        early["1-3"]["verified"] = False
        early["1-4"]["size"] = 20
        early["1-5"] = {"verdict": "?", "strategy": "recovered"}
        early["1-6"]["verified"] = "true"
        candidate = self.write_input("early", "candidates", "1-7", b"123\n")
        self.state("early", early, {"1-7": candidate})
        repeated = self.write_input("checked", "hacks", "1-1", b"456\n")
        self.state("checked", {"1-1": dict(repeated, verified=True)})
        self.write_input("broken", "hacks", "1-8", b"123\n")
        (self.root / "broken" / "state.json").write_text("{")
        self.write_input("malformed", "hacks", "1-9", b"123\n")
        (self.root / "malformed" / "state.json").write_text('{"hacks": []}')
        manifest, output, errors = self.pack("early", "checked", "broken", "malformed")
        self.assertEqual({k: v["confirmation"] for k, v in manifest.items()},
                         {"1-1": "reverified", "1-2": "initial", "1-7": "candidate"})
        self.assertIn("3 tests (1 re-verified + 1 initially confirmed + 1 TLE candidates)", output)
        self.assertEqual(errors.count("Skipped unreadable state"), 2)
        with zipfile.ZipFile(self.dest / "hacks.zip") as archive:
            self.assertEqual(archive.read("1-1.in"), b"456\n")

    def test_interrupted_packaging_preserves_the_previous_archive(self):
        initial = self.write_input("inputs", "hacks", "1-1", b"old\n")
        self.state("inputs", {"1-1": initial})
        self.pack("inputs")
        archive = self.dest / "hacks.zip"
        previous = archive.read_bytes()
        old_names = {p.name for p in self.dest.iterdir()}
        entries = {key: self.write_input("inputs", "hacks", key, b"new\n") for key in ("1-1", "1-2")}
        self.state("inputs", entries)
        driver = """
import os, runpy, signal, sys, zipfile
mode, tool, *args = sys.argv[1:]
write = zipfile.ZipFile.write
def interrupt(z, *args, **kwargs):
    if z.namelist():
        if mode == "kill":
            os.kill(os.getpid(), signal.SIGKILL)
        raise OSError("simulated full disk")
    return write(z, *args, **kwargs)
zipfile.ZipFile.write = interrupt
sys.argv = [tool, *args]
runpy.run_path(tool, run_name="__main__")
"""
        for mode in ("error", "kill"):
            with self.subTest(mode=mode):
                result = subprocess.run([sys.executable, "-B", "-I", "-c", driver, mode, str(TOOL),
                                         str(self.dest), str(self.root / "inputs"), "--dry"], capture_output=True)
                if mode == "error":
                    self.assertIn(b"simulated full disk", result.stderr)
                    self.assertEqual({p.name for p in self.dest.iterdir()}, old_names)
                else:
                    self.assertEqual(result.returncode, -signal.SIGKILL)
                self.assertEqual(archive.read_bytes(), previous)
                with zipfile.ZipFile(archive) as z:
                    self.assertEqual(z.read("1-1.in"), b"old\n")
                    self.assertIsNone(z.testzip())

    def test_partial_json_write_preserves_the_previous_report(self):
        entry = self.write_input("inputs", "hacks", "1-1", b"123\n")
        self.state("inputs", {"1-1": entry})
        self.pack("inputs")
        archive = self.dest / "hacks.zip"
        previous_archive = archive.read_bytes()
        another = self.write_input("inputs", "hacks", "1-2", b"456\n")
        self.state("inputs", {"1-1": entry, "1-2": another})
        (self.dest / "final_server_results.json").write_text('{"1-1": "OLD"}')
        old_names = {p.name for p in self.dest.iterdir()}
        driver = """
import json, runpy, sys
from pathlib import Path
target, tool, *args = sys.argv[1:]
sys.path.insert(0, str(Path(tool).resolve().parents[1]))
from hb import server
server.submit_files = lambda *a, **kw: {"1-1": "HACKED"}
dump = json.dump
def interrupt(data, stream, **kw):
    name = "final_hacks.json" if isinstance(data["1-1"], dict) else "final_server_results.json"
    if name == target:
        stream.write("{")
        raise OSError("interrupted JSON write")
    return dump(data, stream, **kw)
json.dump = interrupt
sys.argv = [tool, *args]
runpy.run_path(tool, run_name="__main__")
"""
        for filename in ("final_hacks.json", "final_server_results.json"):
            with self.subTest(filename=filename):
                path = self.dest / filename
                previous = path.read_bytes()
                result = subprocess.run([sys.executable, "-B", "-I", "-c", driver, filename, str(TOOL),
                                         str(self.dest), str(self.root / "inputs")], capture_output=True)
                self.assertIn(b"interrupted JSON write", result.stderr)
                self.assertEqual(path.read_bytes(), previous)
                self.assertEqual({p.name for p in self.dest.iterdir()}, old_names)
                if filename == "final_hacks.json":
                    self.assertEqual(archive.read_bytes(), previous_archive)

    def test_task_list_filters_stale_results_and_candidates_before_limits(self):
        keep = self.write_input("inputs", "hacks", "1-1", b"123\n")
        stale = self.write_input("inputs", "hacks", "2-1", b"1\n")
        candidate = self.write_input("inputs", "candidates", "2-2", b"1\n")
        self.state("inputs", {"1-1": keep, "2-1": stale}, {"2-2": candidate})
        tasks = self.root / "tasks"
        (tasks / "1").mkdir(parents=True)
        (tasks / "1" / "task.json").write_text(json.dumps({
            "id": "1", "statement": "s", "correct": "c", "wrong": {"1": "w"}}))
        manifest, output, _ = self.pack("inputs", tasks=tasks)
        self.assertEqual(list(manifest), ["1-1"])
        self.assertIn("solutions with a test: 1/1", output)
        manifest, _, _ = self.pack("inputs")
        self.assertEqual(set(manifest), {"1-1", "2-1", "2-2"})

    def test_byte_limit_alone(self):
        chunk = b"1" * (10 * 2**20)
        keep = self.write_input("inputs", "hacks", "1-1", chunk)
        drop = self.write_input("inputs", "hacks", "1-2", chunk + b"1")
        self.state("inputs", {"1-1": keep, "1-2": dict(drop, verified=True)})
        manifest, output, _ = self.pack("inputs")
        self.assertEqual(set(manifest), {"1-1"})
        self.assertIn("1 tests (0 re-verified + 1 initially confirmed + 0 TLE candidates), 10.00 MiB", output)

    def test_archive_limits_and_coverage(self):
        entries = {f"1-{i}": self.write_input("inputs", "hacks", f"1-{i}", b"1\n") for i in range(1, 130)}
        entries["1-130"] = self.write_input("inputs", "hacks", "1-130", b"123\n")
        entries["1-130"]["verified"] = True
        self.state("inputs", entries)
        tasks = self.root / "tasks"
        problem = tasks / "1"
        problem.mkdir(parents=True)
        (problem / "task.json").write_text(json.dumps({
            "id": "1", "statement": "statement.md", "correct": "correct.py",
            "wrong": {str(i): f"wrong{i}.py" for i in range(1, 131)},
        }))
        manifest, output, _ = self.pack("inputs", tasks=tasks)
        self.assertEqual(set(manifest), {f"1-{i}" for i in range(1, 129)})
        self.assertIn("128 tests (0 re-verified + 128 initially confirmed + 0 TLE candidates), 0.00 MiB", output)
        self.assertIn("solutions with a test: 128/130; no test for:", output)
        self.assertIn("'1-129'", output)
        self.assertIn("'1-130'", output)


if __name__ == "__main__":
    unittest.main()
