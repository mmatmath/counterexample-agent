"""The randomized and recursion roles: no work without a signal, reliable hacks only, the signal reaches the model."""
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

from hb.roles import Roles


def hunter(tmp, src, lang="py"):
    path = os.path.join(tmp, "wrong." + lang)
    with open(path, "w", encoding="utf-8") as f:
        f.write(src)
    h = Mock()
    h.prep.wdir = h.prep.build = tmp
    h.alive = {"1"}
    h.key.return_value = "4-1"
    h.corpus = []
    h.gen = None
    h.facts.return_value = ""
    h.cfg.workers = 2
    h.cfg.targeted_seconds = 1
    h.judge.wrongs = {"1": Mock(src=path, lang=lang)}
    h.judge.tle_limit = 2.0
    h.judge.validate.return_value = (True, "")
    h.judge.author_ok.return_value = (Mock(), None)
    return h


class RandomizedRoleTest(unittest.TestCase):
    def test_no_randomness_no_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            h = hunter(tmp, "print(sum(map(int, input().split())))\n")
            self.assertFalse(Roles(h).randomized("1"))
            h.llm.chat.assert_not_called()
            h.judge.verdict.assert_not_called()

    def test_only_inputs_failing_every_run_are_tried(self):
        with tempfile.TemporaryDirectory() as tmp:
            h = hunter(tmp, "import random\nprint(random.randint(1, 2))\n")
            h.llm = None
            always, sometimes = b"always\n", b"sometimes\n"
            runs = iter([None, "WA"] * 10)
            h.judge.verdict.side_effect = lambda s, inp, a: ("WA", None) if inp == always else (next(runs), None)
            roles = Roles(h)
            with patch.object(roles, "_randomized_seeds", return_value=[sometimes, always]):
                roles.randomized("1", seconds=5, runs=5)
            h.try_input.assert_called_once_with(always, "randomized", ["1"])


class RecursionRoleTest(unittest.TestCase):
    def test_no_recursion_no_model_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            h = hunter(tmp, "int main() { return 0; }\n", "cpp")
            self.assertFalse(Roles(h).recursion("1"))
            h.llm.chat.assert_not_called()

    def test_signal_reaches_the_model_and_knobs_are_searched(self):
        with tempfile.TemporaryDirectory() as tmp:
            h = hunter(tmp, "int dfs(int v) {\n  return v ? dfs(v - 1) + 1 : 0;\n}\nint main() { dfs(5); }\n", "cpp")
            roles = Roles(h)
            prog, params = Mock(), {"n": [1, 100000]}
            with patch.object(roles, "_ctx", return_value="CTX"), \
                    patch.object(roles, "_shape_programs", return_value=[(prog, params)]) as shapes, \
                    patch.object(roles, "_param_search", return_value=1.5) as search:
                roles.recursion("1", seconds=3)
            prompt = shapes.call_args.args[1]
            self.assertIn("dfs() at line 1", prompt)
            self.assertIn("CTX", prompt)
            search.assert_called_once()
            self.assertIs(search.call_args.args[1], prog)


if __name__ == "__main__":
    unittest.main()
