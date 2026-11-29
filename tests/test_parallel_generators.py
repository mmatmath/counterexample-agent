"""Order, parallelism and probe coverage of the mathematical generator ensemble."""
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from hb.config import Config
from hb.prepare import MODES, Prep


class GeneratorRoundTests(unittest.TestCase):
    def test_parallel_evaluation_preserves_selection_feedback_and_reuse(self):
        with tempfile.TemporaryDirectory() as folder:
            task = SimpleNamespace(id="1", dir=folder)
            work = Path(folder) / "work"
            prep = Prep(Config(workers=2, llm_parallel=3, roles="math_review"), Mock(), Mock(), task, "", str(work))
            codes = {name: f"# {name}" for name in "ABCD"}
            prep._sample_code = Mock(side_effect=[[codes[n] for n in "ABC"], [codes[n] for n in "CD"]])
            meet, second_finished = threading.Barrier(2), threading.Event()
            validated, author = object(), object()
            sources, builds = [], []
            scores = {"A": 0.875, "B": 0.875, "C": 0.5, "D": 1.0}

            def assess(program, validator, oracle, tl, per_mode=4):
                name = Path(program.src).read_text().split()[-1]
                self.assertEqual((validator, oracle, tl, per_mode), (validated, author, 2, 4))
                sources.append(program.src)
                builds.append(Path(program.cmd[-1]).parent)
                if name in ("A", "B"):
                    meet.wait(timeout=5)
                    if name == "B":
                        second_finished.set()
                    else:
                        self.assertTrue(second_finished.wait(5))
                return scores[name], [f"issue-{name}"]

            with patch.dict(os.environ, {"HB_GEN_ENSEMBLE": "3"}):
                with patch.object(prep, "check_generator", side_effect=assess):
                    with patch("hb.prepare.ThreadPoolExecutor", wraps=ThreadPoolExecutor) as pool:
                        generator = prep.get_generator(validated, author, 2)
                        pool.assert_called_once_with(2)
            self.assertEqual(len(sources), 4)
            self.assertEqual((len(set(sources)), len(set(builds))), (4, 4))
            feedback = prep._sample_code.call_args_list[1].args[0]
            self.assertLess(feedback.index("issue-A"), feedback.index("issue-B"))
            self.assertLess(feedback.index("issue-B"), feedback.index("issue-C"))
            self.assertEqual([(work / f"gen_{i}.py").read_text() for i in range(3)], [codes[n] for n in "DAB"])

            with patch("hb.prepare.run", return_value=SimpleNamespace(ok=True, out=b"1\n", time=0.01)) as run:
                self.assertEqual(prep.check_generator(generator, validated, author, 2), (1, []))
                calls = run.call_args_list
                self.assertEqual([c.kwargs["args"] for c in calls if c.args[0] is generator],
                                 [(str(seed), mode) for mode in MODES for seed in range(4)])
                self.assertEqual(sum(c.args[0] is validated for c in calls), 16)
                self.assertEqual(sum(c.args[0] is author for c in calls), 16)

            with patch.object(prep, "_score_generators") as score:
                self.assertEqual(prep.get_generator(validated, author, 2).src, str(work / "gen.py"))
                manual = Path(task.dir) / "gen.py"
                manual.write_text("print('manual')")
                self.assertEqual(prep.get_generator(validated, author, 2).src, str(manual))
                score.assert_not_called()


if __name__ == "__main__":
    unittest.main()
