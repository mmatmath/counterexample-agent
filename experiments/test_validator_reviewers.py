"""Offline regression tests for independent math input validators and replay in verify."""
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hb.config import Config
from hb.log import Log
from hb.execute import compile_program
from hb.prepare import Prep
from hb.tasks import Task
from run import cmd_verify, setup_task


class ReviewerModel:
    def __init__(self, fail=None, overlap=False):
        self.fail = fail
        self.overlap = overlap
        self.started = {role: threading.Event() for role in ("validator", "validator_2")}
        self.calls = []
        self.lock = threading.Lock()

    def chat(self, messages, sample, tag, **kwargs):
        role = tag.split(":")[-1]
        with self.lock:
            self.calls.append((role, sample, messages[-1]["content"]))
        self.started[role].set()
        if self.overlap:
            other = "validator_2" if role == "validator" else "validator"
            if not self.started[other].wait(3):
                raise RuntimeError("reviewers never ran simultaneously")
        divisor = 2 if role == "validator" else 3
        code = ("import sys\nitems = sys.stdin.read().split()\n"
                f"assert len(items) == 1 and int(items[0]) % {divisor} == 0\n")
        if self.fail == role:
            code = "pass"  # This candidate incorrectly accepts empty input.
        return "```python\n" + code + "\n```"


class ValidatorReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        task_dir = root / "task"
        task_dir.mkdir()
        self.work = root / "work" / "task_1"
        self.work.mkdir(parents=True)
        output = root / "out"
        output.mkdir()
        self.cfg = Config(work_dir=str(self.work.parent), out_dir=str(output))
        self.log = Log(str(output / "log.jsonl"))
        self.task = Task("1", str(task_dir), str(task_dir / "statement.md"), str(task_dir / "author.py"), {})
        Path(self.task.statement).write_text("One integer divisible by 6. Print the integer.")
        Path(self.task.correct).write_text("print(int(input()))")
        self.spec = {"samples": [{"input": "6", "output": "6"}], "time_limit_sec": 2, "memory_limit_mb": 256}
        (self.work / "spec.json").write_text(json.dumps(self.spec))
        env = patch.dict(os.environ, {"HB_GUARANTEE_PROBES": "0", "HB_VALIDATORS": "2", "HB_SAMPLES": "2"})
        env.start()
        self.addCleanup(env.stop)

    def prepare(self, model):
        prep = Prep(self.cfg, model, self.log, self.task, Path(self.task.statement).read_text(), str(self.work))
        prep.spec = self.spec
        return prep.get_validators()

    def test_parallel_review_and_verify_without_environment(self):
        model = ReviewerModel(overlap=True)
        self.assertEqual([p.name for p in self.prepare(model)], ["validator", "validator_2"])
        first = {(s, prompt) for slot, s, prompt in model.calls if slot == "validator"}
        second = {(s, prompt) for slot, s, prompt in model.calls if slot == "validator_2"}
        self.assertTrue({p for s, p in first}.isdisjoint({p for s, p in second}))
        self.assertTrue({s for s, p in first}.isdisjoint({s for s, p in second}))
        with patch.dict(os.environ, {"HB_VALIDATORS": "1"}):
            h = setup_task(self.cfg, None, self.log, self.task, verify=True)
            self.assertTrue(h.judge.validate(b"6\n")[0])
            self.assertFalse(h.judge.validate(b"2\n")[0])
            self.assertFalse(h.judge.validate(b"3\n")[0])
            # A subsequent single-review run updates the roster even with the old second file still in work.
            self.assertEqual(len(self.prepare(None)), 1)
            h = setup_task(self.cfg, None, self.log, self.task, verify=True)
            self.assertTrue(h.judge.validate(b"2\n")[0])

    def test_secondary_survives_primary_self_test_failure(self):
        self.assertEqual([p.name for p in self.prepare(ReviewerModel(fail="validator"))], ["validator_2"])
        h = setup_task(self.cfg, None, self.log, self.task, verify=True)
        self.assertEqual(h.judge.validator.name, "validator_2")
        self.assertFalse(h.judge.validate(b"2\n")[0])

    def test_verify_records_missing_saved_reviewer(self):
        self.prepare(ReviewerModel())
        (self.work / "validator_2.py").unlink()
        state = Path(self.cfg.out_dir) / "state.json"
        state.write_text(json.dumps({"hacks": {"1-1": {"verdict": "WA", "verified": True}}}))
        with patch("run.discover", return_value=[self.task]):
            cmd_verify(SimpleNamespace(tasks=self.task.dir), self.cfg, self.log)
        self.assertFalse(json.loads(state.read_text())["hacks"]["1-1"]["verified"])
        report = json.loads((state.parent / "verify.json").read_text())
        self.assertIn("validator_2", report["1-1"]["notes"][0])

    def test_math_generators_receive_distinct_designs_and_obey_both_reviewers(self):
        model = ReviewerModel()
        validators = self.prepare(model)
        prompts = []

        class GeneratorModel:
            def chat(self, messages, sample, **kwargs):
                prompts.append(messages[-1]["content"])
                return "```python\nprint(6)  # design " + str(sample) + "\n```"

        self.cfg.roles = "math_review"
        prep = Prep(self.cfg, GeneratorModel(), self.log, self.task, Path(self.task.statement).read_text(), str(self.work))
        prep.spec = self.spec
        author = compile_program(self.task.correct, prep.build, "author")
        with patch.dict(os.environ, {"HB_GEN_ENSEMBLE": "3"}):
            with patch.object(prep, "check_generator", return_value=(1.0, [])) as check:
                self.assertIsNotNone(prep.get_generator(validators[0], author, 2, validators[1:]))
                self.assertTrue(all(c.kwargs["extra_validators"] == validators[1:] for c in check.call_args_list))
        self.assertEqual(len(set(prompts)), 3)
        for prompt in prompts:
            self.assertIn("python3 gen.py SEED MODE", prompt)
            self.assertIn("genlib", prompt)
            self.assertNotIn("Known worst-case structures", prompt)

        test_gen = self.work / "partial.py"
        test_gen.write_text("print(2)")
        gen = compile_program(str(test_gen), prep.build, "gen")
        score, problems = prep.check_generator(gen, validators[0], author, 2, per_mode=1, extra_validators=validators[1:])
        self.assertEqual(score, 0.0)
        self.assertTrue(all("validator_2" in problem for problem in problems))


if __name__ == "__main__":
    unittest.main()
