"""Exercise generator selection, checker probes and WA verification using a local fake Qwen."""
import json
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hb.config import Config
from hb.log import Log
from hb.tasks import discover
from run import setup_task


STATEMENT = """Input is one integer n from 1 through 9. Print any integer with absolute value n.
Example
Input
2
Output
2
"""
VALIDATOR = """import sys
values = sys.stdin.read().split()
raise SystemExit(0 if len(values) == 1 and values[0].isdigit() and 1 <= int(values[0]) <= 9 else 1)
"""
CHECKER = """from pathlib import Path
import sys
number = int(Path(sys.argv[1]).read_text())
output = Path(sys.argv[2]).read_text().split()
raise SystemExit(0 if len(output) == 1 and abs(int(output[0])) == number else 1)
"""
LAX_CHECKER = """from pathlib import Path
import sys
raise SystemExit(0 if Path(sys.argv[2]).read_text().split() else 1)
"""


class FakeQwen:
    def __init__(self):
        self.tags = []

    def chat(self, messages, *, tag, sample=0, **kwargs):
        self.tags.append(tag)
        kind = tag.split(":")[-1]
        if kind == "spec":
            return json.dumps({"multiple_answers": True, "input_format": "one integer from 1 to 9"})
        if kind == "gviol":
            return ""
        if kind == "validator":
            code = VALIDATOR
        elif kind == "gen":
            code = f"import sys\nprint(1 + (int(sys.argv[1]) + {sample}) % 9)\n"
        elif kind == "checker":
            code = CHECKER if sample % 2 else LAX_CHECKER
        else:
            raise AssertionError(f"unexpected request {tag}")
        return chr(96) * 3 + "python\n" + code + chr(96) * 3


def main():
    with tempfile.TemporaryDirectory(prefix="hackbot_smoke_") as directory:
        root = Path(directory)
        task_dir = root / "tasks" / "1"
        task_dir.mkdir(parents=True)
        (task_dir / "statement.md").write_text(STATEMENT)
        (task_dir / "1-correct.py").write_text("print(int(input()))\n")
        (task_dir / "1-1.py").write_text("print(0)\n")
        out = root / "out"
        out.mkdir()
        config = Config(work_dir=str(root / "work"), out_dir=str(out), roles="math_review", llm_parallel=3)
        task, = discover(str(task_dir))
        model = FakeQwen()
        hunter = setup_task(config, model, Log(str(out / "log.jsonl")), task)
        assert hunter is not None and hunter.gen is not None and hunter.judge.checker is not None
        assert len(set(t.split(":")[-1] for t in model.tags) & {"validator", "gen", "checker"}) == 3
        assert len(list(Path(hunter.prep.wdir).glob("gen_[0-9]*.py"))) >= 2
        assert hunter.judge.answers_equal(b"3\n", b"3\n", b"-3\n")
        assert not hunter.judge.answers_equal(b"3\n", b"3\n", b"0\n")
        assert not hunter.judge.validate(b"100\n")[0]
        assert hunter.try_input(b"3\n", "smoke", ["1"]) == {"1": "WA"}
        replay = setup_task(config, None, Log(str(out / "log.jsonl")), task, verify=True)
        assert replay is not None and replay.judge.confirm("1", b"3\n")[0] == "WA"
    print("OK: independent generators, checker selection, accepted alternatives and reproducible WA")


if __name__ == "__main__":
    main()
