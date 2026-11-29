"""The deadline path can use a tested validator while an independent proposal is still in flight."""

import os
import tempfile
import threading
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from hb.config import Config
from hb.execute import compile_program, run
from hb.prepare import Prep


class PreparationScheduleTests(TestCase):
    def test_validated_result_does_not_wait_for_straggler(self):
        release = threading.Event()
        slow_entered = threading.Event()
        generator_started = threading.Event()
        checker_started = threading.Event()
        slow_finished = threading.Event()
        calls = []
        active = 0
        largest = 0
        lock = threading.Lock()

        def chat(messages, *, tag, sample=0, **kwargs):
            nonlocal active, largest
            stage = tag.split(":")[-1]
            with lock:
                calls.append((stage, sample))
                active += 1
                largest = max(largest, active)
            try:
                if stage == "validator":
                    if sample == 0:
                        slow_entered.set()
                        try:
                            if not release.wait(8):
                                raise AssertionError("the search waited for a discarded slow validator")
                        finally:
                            slow_finished.set()
                    if sample == 1:
                        return chr(96) * 3 + "python\npass\n" + chr(96) * 3
                    if not (generator_started.wait(4) and checker_started.wait(4)):
                        raise AssertionError("initial drafts were serialized")
                    code = "import sys\nv=sys.stdin.read().split()\nassert len(v)==1 and v[0] in ('1','2','3')"
                elif stage == "gen":
                    generator_started.set()
                    code = f"print({1 + sample % 3})"
                elif stage == "checker":
                    checker_started.set()
                    code = f"# checker {sample}\npass"
                else:
                    raise AssertionError(stage)
                return chr(96) * 3 + "python\n" + code + "\n" + chr(96) * 3
            finally:
                with lock:
                    active -= 1

        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            os.environ,
            {
                "HB_DEADLINE": "9999999999",
                "HB_GEN_ENSEMBLE": "2",
                "HB_SAMPLES": "3",
                "HB_GUARANTEE_PROBES": "0",
            },
        ):
            root = Path(tmp)
            task = SimpleNamespace(id="1", dir=str(root))
            work = root / "work"
            prep = Prep(
                Config(roles="math_review", llm_parallel=7, workers=2),
                SimpleNamespace(chat=chat),
                Mock(),
                task,
                "Print any valid answer.",
                str(work),
            )
            prep.spec = {"multiple_answers": True, "samples": [{"input": "2", "output": "2"}]}
            author_path = root / "author.py"
            author_path.write_text("print(int(input()))")
            author = compile_program(str(author_path), prep.build, "author")
            observed = []

            def score(gen, validator, reference, tl):
                self.assertEqual(validator.name, "validator")
                self.assertIs(reference, author)
                observed.append(gen.name)
                return 1, []

            try:
                with patch.object(prep, "check_generator", side_effect=score), patch.object(
                    prep, "_checker_cases", return_value=[(b"2", b"2")]
                ) as cases, patch.object(prep, "_probe_checker", return_value=([], [], 3)):
                    with prep.overlap_proposals():
                        validator = prep.get_validator()
                        self.assertFalse(run(validator, b"", tl=1).ok)
                        self.assertTrue(slow_entered.is_set())
                        self.assertFalse(release.is_set())
                        generator = prep.get_generator(validator, author, 2)
                        checker = prep.get_checker(author, generator, 2)
                    self.assertFalse(slow_finished.is_set())
                    self.assertEqual(checker.name, "checker")
                    cases.assert_called_once_with(author, generator, 2)
                self.assertEqual(len(observed), 2)
                self.assertLessEqual(largest, prep.cfg.llm_parallel)
                self.assertEqual(Counter(stage for stage, _ in calls), {"validator": 3, "gen": 2, "checker": 3})
                previous = list(calls)
                with prep.overlap_proposals():
                    prep.get_validator()
                    prep.get_generator(validator, author, 2)
                    prep.get_checker(author, generator, 2)
                self.assertEqual(calls, previous)
            finally:
                release.set()
