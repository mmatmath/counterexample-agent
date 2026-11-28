"""Targeted search for solutions that survived stress testing.

The model sees the statement, the reference, the surviving solution and what was
already tried. It answers with a hypothesis and either a literal test (```text)
or a generator (```python, `python gen.py SEED`). A hypothesis only counts after
the test is validated and the failure is reproduced by running it.
"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

from . import llm
from .runner import run_script
from .stress import Session, StressStats, run_timeout
from .tools import WORK, normalize

ATTEMPTS = 3
GEN_SEEDS = 30

TASK = """A solution to the problem below is believed to be WRONG, but it agreed with the correct
solution on {tests} random tests (tiny random tests, boundary tests and a few maximum-size tests).
Find a VALID input on which it fails: wrong answer, runtime error, or more than {tl3} seconds of
CPU time (the limit is {tl} s; only clear time-limit failures count).

Be brief (your whole reply must fit in 3000 tokens). First, in at most 5 sentences, name the concrete bug (line, condition, overflow, precision,
complexity...) and the input that triggers it. Then give EITHER
- the test itself in one ```text block (only if it is short), OR
- a generator in one ```python block: `python gen.py SEED` prints one test
  (use random.Random(SEED)); we will try {seeds} seeds. Use this for large tests.
The test must satisfy every constraint and guarantee of the statement.

PROBLEM STATEMENT:
{statement}

CORRECT SOLUTION:
{reference}

SOLUTION TO BREAK ({name}):
{solution}
"""


def _tokens_file():
    return WORK / "tokens_by_hack.json"


def _add_tokens(key: str, ti: int, to: int):
    f = _tokens_file()
    data = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    a, b = data.get(key, [0, 0])
    data[key] = [a + ti, b + to]
    f.write_text(json.dumps(data, indent=1), encoding="utf-8")


def _outputs(s: Session, sid: str, test: bytes) -> str:
    ref = s.p.reference.run(test, timeout=run_timeout(s.p))
    sol = s.p.solutions[sid].run(test, timeout=run_timeout(s.p))
    cut = lambda b: b.decode(errors="replace")[:200]
    return f"correct solution: {ref.short()} output: {cut(ref.stdout)!r}\nyour target: {sol.short()} output: {cut(sol.stdout)!r}"


def _attempt(s: Session, sid: str, text: str, stats: StressStats) -> tuple[bool, str]:
    """Run what the model proposed. Returns (hacked, feedback)."""
    literal = llm.code_blocks(text, "text")
    gen = llm.last_python(text)
    if literal:
        test = normalize(literal[-1].encode())
        ok, why = s.tools.is_valid(test)
        if not ok:
            return False, f"Your test is INVALID: {why}"
        s.try_test(test, "targeted", stats, validated=True)
        if sid not in s.open_solutions():
            return True, ""
        return False, "The test is valid but did not break the solution.\n" + _outputs(s, sid, test)
    if gen:
        with tempfile.TemporaryDirectory() as td:
            g = Path(td) / "gen.py"
            g.write_text(gen, encoding="utf-8")
            invalid, err, last = 0, "", None
            for seed in range(1, GEN_SEEDS + 1):
                r = run_script(g, [str(seed)], timeout=30)
                if r.status != "OK":
                    return False, f"Your generator crashed: {r.stderr.decode(errors='replace')[-400:]}"
                if not r.stdout.strip():
                    return False, ("Your generator printed nothing. It must print the test to stdout when run as "
                                   "`python gen.py SEED` (call your main function at module level).")
                test = normalize(r.stdout)
                ok, why = s.tools.is_valid(test)
                if not ok:
                    invalid += 1
                    err = why
                    continue
                last = test
                s.try_test(test, "targeted", stats, validated=True)
                if sid not in s.open_solutions():
                    return True, ""
            if last is None:
                return False, f"All generated tests were INVALID, e.g.: {err}"
            fb = f"{GEN_SEEDS} generated tests ({invalid} invalid) did not break the solution. On the last one:\n"
            return False, fb + _outputs(s, sid, last)
    return False, "No ```text test and no ```python generator found in your reply."


def targeted_search(s: Session, log=print, attempts: int = ATTEMPTS):
    if not llm.available() or s.tools is None:
        return
    ref_code = s.p.reference.path.read_text(encoding="utf-8", errors="replace")
    for sid in list(s.open_solutions()):
        prog = s.p.solutions[sid]
        stats = StressStats()
        task = TASK.format(tests=s.tests_total, tl=s.p.time_limit, tl3=s.p.time_limit * 3, seeds=GEN_SEEDS,
                           statement=s.p.statement, reference=ref_code, name=prog.path.name,
                           solution=prog.path.read_text(encoding="utf-8", errors="replace"))
        hist = [{"role": "system", "content": "You are an expert at breaking competitive programming solutions."},
                {"role": "user", "content": task}]
        before = llm.usage()
        for k in range(attempts):
            try:
                text = llm.chat(hist, tag=f"{s.p.tid}-{sid}:targeted{k + 1}", max_tokens=3000)
            except llm.LLMError as e:
                log(f"  targeted {s.p.tid}-{sid}: LLM error {e}")
                break
            hist.append({"role": "assistant", "content": text})
            hacked, fb = _attempt(s, sid, text, stats)
            if hacked:
                log(f"  targeted {s.p.tid}-{sid}: hacked on attempt {k + 1}")
                break
            log(f"  targeted {s.p.tid}-{sid}: attempt {k + 1} failed: {fb.splitlines()[0][:100]}")
            hist.append({"role": "user", "content": fb + "\nThink again about the bug and try a different test."})
        after = llm.usage()
        _add_tokens(f"{s.p.tid}-{sid}", after["in"] - before["in"], after["out"] - before["out"])
