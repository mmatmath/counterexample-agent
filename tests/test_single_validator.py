"""Regression coverage for primary input validation and independent output checkers."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from hb.config import Config
from hb.execute import compile_program
from hb.judge import Judge
from hb.prepare import Prep


class SingleValidatorTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        task_dir = self.root / "task"
        task_dir.mkdir()
        self.work = self.root / "work"
        self.cfg = Config()
        task = SimpleNamespace(id="1", dir=str(task_dir))
        self.prep = Prep(self.cfg, None, Mock(), task, "Print any optimal assignment.", str(self.work))

    def program(self, name, source):
        path = self.root / (name + ".py")
        path.write_text(source)
        return compile_program(str(path), str(self.work / "build"), name)

    def test_primary_validator_controls_input_and_reference_controls_verdict(self):
        (self.work / "validator.py").write_text("import sys\nassert int(sys.stdin.read()) in (3, 4)")
        (self.work / "validator_2.py").write_text("raise SystemExit(1)")
        (self.work / "validators.json").write_text('["validator_2"]')
        (self.work / "naive.py").write_text("print(0)")
        schema = {"blocks": [{"fields": [{"name": "n", "type": "int", "min": 3, "max": 3}]}]}
        (self.work / "schema.json").write_text(json.dumps(schema))
        self.assertEqual(self.prep.get_schema(), schema)
        primary = self.prep.get_validator()
        author = self.program("author", "print(int(input()))")
        wrong = self.program("wrong", "print(0)")
        judge = Judge(self.cfg, "1", author, {"a": wrong}, 1, 128, primary)
        self.assertTrue(judge.validate(b"4\n")[0])
        self.assertFalse(judge.validate(b"2\n")[0])
        self.assertEqual(judge.confirm("a", b"4\n")[0], "WA")
        self.assertIsNone(judge.confirm("a", b"2\n")[0])

    def test_generated_full_output_checkers_survive_independent_replay(self):
        author = self.program("author", "print('1')")
        self.prep.spec = {"multiple_answers": True, "samples": [{"input": "1", "output": "1"}]}
        self.prep.llm = Mock()
        # Both programs accept the reference and reject empty, truncated or numerically changed outputs.
        # Their alternative valid witnesses differ. The consensus must admit either witness.
        def output_checker(allowed):
            return ("import sys\nfrom pathlib import Path\n"
                    f"assert Path(sys.argv[2]).read_text().split() in (['1'], [{allowed!r}])")
        self.prep._sample_code = Mock(return_value=[output_checker("A"), output_checker("B")])
        checker = self.prep.get_checker(author, None, 1)
        self.prep._sample_code.assert_called_once()
        cached = self.prep.get_checker(author, None, 1)
        self.assertEqual(cached.src, checker.src)
        judge = Judge(self.cfg, "1", author, {}, 1, 128, checker=cached)
        judge.extra_checkers = self.prep.extra_checkers()
        self.assertEqual(len(judge.extra_checkers), 1)
        self.assertTrue(judge.answers_equal(b"1\n", b"1\n", b"B\n"))
        self.assertFalse(judge.answers_equal(b"1\n", b"1\n", b"Z\n"))

    def test_value_checker_fallback_uses_verified_reference_pair(self):
        author = self.program("author", "print('2 abc')")
        self.prep.spec = {"multiple_answers": True, "samples": [{"input": "3", "output": "2 abc"}]}
        self.prep.llm = Mock()
        def propose(prompt, n, tag, attempt):
            if tag == "checker":
                return ["raise SystemExit(1)"]
            return ["from pathlib import Path\nimport sys\n"
                    "out = Path(sys.argv[2]).read_text().split()\n"
                    "ref = Path(sys.argv[3]).read_text().split()\n"
                    "assert out and out[0] == ref[0]"]
        self.prep._sample_code = propose
        checker = self.prep.get_checker(author, None, 1)
        judge = Judge(self.cfg, "1", author, {}, 1, 128, checker=checker)
        self.assertTrue(judge.answers_equal(b"3\n", b"2 abc\n", b"2 xyz\n"))
        self.assertFalse(judge.answers_equal(b"3\n", b"2 abc\n", b"9 xyz\n"))


if __name__ == "__main__":
    unittest.main()
