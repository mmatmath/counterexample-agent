"""Offline regressions for the RNG role, fresh processes and independent verification."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hb.config import Config
from hb.roles import Roles
from hb.tasks import discover
from run import cmd_verify, run_solution_roles, setup_task


FIXED_SEED = """import random as rnd
n = int(input())
generator = rnd.Random(17)
print(n + generator.choice([-1, 1]) * int(n == 7))
"""


class RngRoleTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.tasks = self.root / "tasks"
        self.problem = self.tasks / "1"
        self.problem.mkdir(parents=True)
        (self.problem / "statement.md").write_text("Print the same integer n. Input is one integer from 1 to 9.\n")
        (self.problem / "1-correct.py").write_text("print(int(input()))\n")
        self.cfg = Config(work_dir=str(self.root / "work"), out_dir=str(self.root / "out"),
                          roles="rng", workers=1, llm_parallel=1, llm_rounds=1, llm_hypotheses=1,
                          targeted_seconds=12, sol_tokens=10000, token_budget=50000, problems_json="")
        self.log = Mock()
        self.model = Mock()
        self.model.used.return_value = 0
        env = patch.dict(os.environ, {"HB_DEADLINE": "0", "HB_RNG_REPEATS": "4"})
        env.start()
        self.addCleanup(env.stop)

    def hunter(self, candidate, validator=True):
        (self.problem / "1-1.py").write_text(candidate)
        if validator:
            (self.problem / "validator.py").write_text("import sys\nn, = map(int, sys.stdin.read().split())\nassert 1 <= n <= 9\n")
        task, = discover(str(self.tasks))
        h = setup_task(self.cfg, None, self.log, task)
        self.assertIsNotNone(h)
        h.llm = self.model
        return h

    def reply(self, inputs, **extra):
        self.model.chat.return_value = json.dumps({"hypothesis": "Check integer equality.", "inputs": inputs, **extra})

    def events(self, kind):
        return [call.kwargs for call in self.log.event.call_args_list if call.args == (kind,)]

    def test_comments_strings_and_an_unused_import_are_not_rng_calls(self):
        h = self.hunter('import random as rnd\n# rnd.shuffle(xs)\ns = "rnd.random()"\nprint(int(input()))\n')
        self.assertFalse(Roles(h).rng("1"))
        self.model.chat.assert_not_called()
        self.assertFalse(h.state.data["hacks"])

    def test_constructor_without_a_draw_does_not_call_qwen(self):
        h = self.hunter("import random as rnd\ng = rnd.Random(17)\nprint(int(input()))\n")
        self.assertFalse(Roles(h).rng("1"))
        self.model.chat.assert_not_called()
        scans = self.events("rng_scan")
        self.assertEqual([f["kind"] for f in scans[0]["findings"]], ["constructor"])
        self.assertFalse(self.events("rng_trials"))

    def test_seeded_alias_finds_stable_wrong_answer_and_verifies_from_disk(self):
        h = self.hunter(FIXED_SEED, validator=False)
        self.reply(["7\n"])
        with patch.object(h.judge, "confirm", wraps=h.judge.confirm) as confirm:
            self.assertTrue(Roles(h).rng("1"))
        self.assertTrue(confirm.called)
        scans = self.events("rng_scan")
        findings = [f for event in scans for f in event["findings"]]
        draw, = [f for f in findings if f["kind"] == "draw"]
        self.assertEqual(draw["seed"], "fixed")
        self.assertIn(draw["snippet"], FIXED_SEED.splitlines()[draw["line"] - 1])
        prompt = self.model.chat.call_args.args[0][-1]["content"]
        self.assertIn(draw["snippet"], prompt)
        record = h.state.data["hacks"]["1-1"]
        self.assertEqual((record["strategy"], record["verdict"]), ("rng", "WA"))
        self.assertNotIn("verified", record)
        trials = [m for m in self.events("rng_trials") if m["status"] == "reproduced"]
        self.assertEqual(len(trials), 1)
        self.assertEqual(trials[0]["histogram"], {"OK": 0, "WA": 4, "RE": 0, "TLE": 0, "MLE": 0})
        self.assertEqual((trials[0]["repeats"], trials[0]["requested_repeats"]), (4, 4))
        before_verify = self.model.chat.call_count
        with contextlib.redirect_stdout(io.StringIO()):
            cmd_verify(SimpleNamespace(tasks=str(self.tasks)), self.cfg, self.log)
        out = Path(self.cfg.out_dir)
        self.assertIs(json.loads((out / "state.json").read_text())["hacks"]["1-1"]["verified"], True)
        self.assertEqual(json.loads((out / "verify.json").read_text())["1-1"]["rechecks"], ["WA", "WA"])
        self.assertEqual(self.model.chat.call_count, before_verify)

    def test_mixed_outcomes_are_diagnostic_and_next_candidate_is_tried(self):
        # Fresh processes alternate seeds 0 and 1, whose first choice from (0, 1) is 1 and 0 respectively.
        counter = self.root / "trial_counter"
        candidate = f"""import random as rnd
from pathlib import Path
n = int(input())
seed = 0
if n == 1:
    p = Path({str(counter)!r})
    trial = int(p.read_text()) if p.exists() else 0
    p.write_text(str(trial + 1))
    seed = trial % 2
print(n + rnd.Random(seed).choice((0, 1)))
"""
        h = self.hunter(candidate)
        self.cfg.llm_rounds = 2
        self.model.chat.side_effect = [
            json.dumps({"hypothesis": "Test the first integer", "inputs": [["1\n"]]}),
            json.dumps({"hypothesis": "Try a different integer", "inputs": [["2\n"]]}),
        ]
        with patch.object(h.judge, "confirm", wraps=h.judge.confirm) as confirm:
            self.assertTrue(Roles(h).rng("1"))
        self.assertEqual([c.args[1].strip() for c in confirm.call_args_list], [b"2"])
        second_prompt = self.model.chat.call_args_list[1].args[0][-1]["content"]
        self.assertIn('"status": "unstable"', second_prompt)
        mixed = [e for e in self.events("rng_trials") if e["status"] == "unstable"]
        self.assertEqual(len(mixed), 1)
        self.assertEqual(mixed[0]["histogram"], {"OK": 2, "WA": 2, "RE": 0, "TLE": 0, "MLE": 0})
        self.assertEqual((mixed[0]["repeats"], mixed[0]["requested_repeats"]), (4, 4))
        self.assertEqual((Path(self.cfg.out_dir) / "hacks" / "1-1.in").read_text().strip(), "2")

    def test_generator_only_reply_creates_a_real_witness(self):
        h = self.hunter(FIXED_SEED)
        self.reply([], generator="def generate(seed, scale):\n    return '7\\n'\n")
        self.assertTrue(Roles(h).rng("1"))
        self.assertEqual((Path(self.cfg.out_dir) / "hacks" / "1-1.in").read_text().strip(), "7")

    def test_repeated_wa_needs_independent_final_confirmation(self):
        h = self.hunter(FIXED_SEED)
        self.reply(["7"])
        with patch.object(h.judge, "confirm", return_value=(None, "not reproduced")) as confirm:
            self.assertFalse(Roles(h).rng("1"))
        self.assertTrue(confirm.called)
        self.assertEqual(h.state.data["hacks"], {})
        self.assertIn("1", h.alive)
        self.assertTrue(any(e["status"] == "unconfirmed" for e in self.events("rng_trials")))

    def test_expired_deadline_or_exhausted_tokens_stop_the_role_before_chat(self):
        h = self.hunter(FIXED_SEED)
        for deadline, used in [(time.time() - 1, 0), (0, self.cfg.sol_tokens)]:
            with self.subTest(deadline=deadline, used=used), patch.dict(os.environ, {"HB_DEADLINE": str(deadline)}):
                self.model.used.return_value = used
                self.assertFalse(Roles(h).rng("1"))
                self.model.chat.assert_not_called()
                self.assertFalse(self.events("rng_trials"))

    def test_dispatch_preserves_deadline_and_solution_token_limit(self):
        h = self.hunter(FIXED_SEED)
        for deadline, used in [(time.time() + 1, 0), (0, self.cfg.sol_tokens)]:
            with self.subTest(deadline=deadline, used=used), patch.dict(os.environ, {"HB_DEADLINE": str(deadline)}):
                self.model.used.return_value = used
                run_solution_roles(h, "1", ["rng"], 1, self.model, self.log)
                self.model.chat.assert_not_called()
                self.assertFalse(self.events("error"))
        self.assertTrue(self.events("sol_budget"))


if __name__ == "__main__":
    unittest.main()
