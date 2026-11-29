"""Exercise the real launcher with a local five-task judge fixture and no model or network."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]

RUN = """
import json, os, subprocess, sys, time
from pathlib import Path
args = sys.argv[1:]
tasks = Path(args[args.index('--tasks') + 1])
if args[0] == 'inspect':
    for d in sorted(tasks.iterdir()):
        print(f'task {d.name}: dir={d}')
else:
    task = args[args.index('--only') + 1]
    out = Path(args[args.index('--out-dir') + 1])
    out.mkdir(exist_ok=True)
    for_file = out / args[0]
    for_file.write_text(json.dumps(dict(deadline=int(os.environ['HB_DEADLINE']), time=time.time(),
                                       cap=os.getenv('HB_TOKEN_BUDGET'), per_sol=os.getenv('HB_SOL_TOKENS'),
                                       hourly=os.getenv('HB_HOURLY_TOKENS'))))
    if args[0] == 'hunt':
        (out / 'hacks').mkdir(exist_ok=True)
        (out / 'hacks' / (task + '-1.in')).write_text('1')
        if os.getenv('TEST_STALL') == 'hunt':
            p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'], start_new_session=True)
            (out / 'detached.pid').write_text(str(p.pid))
            time.sleep(120)
"""
PACK = """
import os, sys, time
from pathlib import Path
if os.getenv('TEST_STALL') == 'pack':
    time.sleep(120)
folder = Path(sys.argv[1])
folder.mkdir(exist_ok=True)
(folder / 'hacks.zip').write_bytes(b'fixture')
print('5 tests (fixture); dry=' + str('--dry' in sys.argv))
"""


class LauncherDeadlineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "checkout with spaces"
        self.root.mkdir()
        for file in ("start.sh", "scripts/run_until.py", "hb/tasks.py"):
            target = self.root / file
            target.parent.mkdir(exist_ok=True)
            shutil.copyfile(ROOT / file, target)
        self.tasks = self.root / "inputs"
        for number in range(1, 6):
            task = self.tasks / str(number)
            task.mkdir(parents=True)
            (task / f"{number}-correct.py").write_text("print(1)")
            (task / f"{number}-1.py").write_text("print(0)")
            (task / "statement.md").write_text("Return the value.")
        (self.root / "run.py").write_text(RUN)
        (self.root / "tools").mkdir()
        (self.root / "tools" / "final_submit.py").write_text(PACK)
        self.run_dir = self.root / "output"

    def launch(self, *args, **options):
        env = {"PATH": os.environ["PATH"], "HB_RUN_DIR": str(self.run_dir), "HB_KEY": "fixture", "HB_PASSES": "1",
               **options}
        if not args:
            args = (str(self.tasks), "--no-submit")
        return subprocess.run(["bash", str(self.root / "start.sh"), *args],
                              cwd=self.root, env=env, capture_output=True, text=True, timeout=15)

    def test_short_shared_deadline_reaps_detached_solvers_before_replay_and_pack(self):
        start = time.time()
        p = self.launch(HB_TIME_BUDGET="8", TEST_STALL="hunt")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertLess(time.time() - start, 8.35)
        events = []
        for i in range(1, 6):
            out = self.run_dir / f"out_{i}"
            hunt, verify = [json.loads((out / phase).read_text()) for phase in ("hunt", "verify")]
            events.extend([hunt, verify])
            self.assertLess(verify["time"], hunt["deadline"])
            self.assertFalse(Path("/proc", (out / "detached.pid").read_text()).exists())
        self.assertEqual(len({e["deadline"] for e in events}), 1)
        self.assertTrue(all((e["cap"], e["per_sol"], e["hourly"]) == ("0", "0", "0") for e in events))
        self.assertIn("dry=True", (self.run_dir / "final_report.txt").read_text())

    def test_default_wall_and_partial_final_preserve_previous_report(self):
        start = time.time()
        p = self.launch(HB_ROLES="corpus", HB_TOKEN_BUDGET="123", HB_SOL_TOKENS="17", HB_HOURLY_TOKENS="99")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        event = json.loads((self.run_dir / "out_1" / "hunt").read_text())
        self.assertLess(abs(event["deadline"] - start - 1800), 1.1)
        self.assertEqual((event["cap"], event["per_sol"], event["hourly"]), ("123", "17", "99"))
        report = self.run_dir / "final_report.txt"
        original = report.read_bytes()
        start = time.time()
        p = self.launch(HB_TIME_BUDGET="4", TEST_STALL="pack")
        self.assertEqual(p.returncode, 124, p.stdout + p.stderr)
        self.assertLess(time.time() - start, 4.35)
        self.assertEqual(report.read_bytes(), original)
        self.assertNotIn("== packed (final)", p.stdout)
        self.assertIn("final snapshot incomplete", p.stderr)

    def test_invalid_options_report_actionable_errors_before_hunting(self):
        for option in ("--client", "--rehunt"):
            for tail in ([], ["--no-submit"]):
                with self.subTest(option=option, tail=tail):
                    p = self.launch(str(self.tasks), option, *tail)
                    self.assertNotEqual(p.returncode, 0)
                    self.assertIn(option + " requires a value", p.stderr)
        p = self.launch(str(self.tasks), "--client", "does not exist.py")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("client file not found: does not exist.py", p.stderr)
        p = self.launch(str(self.tasks), "--no-submit", "--rehunt", "9-2")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("Unknown --rehunt solution", p.stderr)
        self.assertFalse((self.run_dir / "out_1" / "hunt").exists())
        unusable = self.root / "file instead of output folder"
        unusable.write_text("original")
        p = self.launch(HB_RUN_DIR=str(unusable))
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("cannot create run directory", p.stderr)
        self.assertEqual(unusable.read_text(), "original")

    def test_spaces_nested_output_and_previously_staged_input(self):
        source = self.tasks / "case with spaces"
        (self.tasks / "1").rename(source)
        output = source / "my run"
        p = self.launch(str(source), "--no-submit", "--rehunt", "case with spaces-1", HB_RUN_DIR=str(output))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue((output / "out_case with spaces" / "hunt").is_file())
        staged = output / "tasks_input" / "case with spaces"
        self.assertTrue((staged / "statement.md").is_file())
        self.assertFalse((staged / output.name).exists())
        p = self.launch(str(staged), "--no-submit", HB_RUN_DIR=str(output))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue((staged / "statement.md").is_file())

    def test_autolocates_nested_client_and_prefers_explicit_path(self):
        nested = self.root / "client" / "client.py"
        nested.parent.mkdir()
        override = self.root / "my client.py"
        for client in (nested, override):
            client.write_text("import sys\nfrom pathlib import Path\n"
                              "Path(__file__).with_suffix('.used').write_text(sys.argv[1])\n"
                              "print('{\"problems\": []}')")
        p = self.launch(str(self.tasks))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(nested.with_suffix(".used").read_text(), "problems")
        self.assertIn("dry=False", (self.run_dir / "final_report.txt").read_text())
        nested.with_suffix(".used").unlink()
        p = self.launch(str(self.tasks), "--client", override.name)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(override.with_suffix(".used").read_text(), "problems")
        self.assertFalse(nested.with_suffix(".used").exists())
