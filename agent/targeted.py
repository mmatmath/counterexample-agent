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

ATTEMPTS = 4
GEN_SEEDS = 30
REPLY_TOKENS = 2000
# One angle per attempt (after Andrey's ROLE_GUIDANCE): different hypotheses instead of the same one.
ANGLES = [
    ("logic", "Trace the decisive branches and conditions of the target code. Find the wrong assumption and "
              "exhaust a small domain around it."),
    ("numeric", "Probe allowed signs, magnitudes, digit lengths, rounding, integer overflow, precision and "
                "modular arithmetic (values congruent modulo a constant used in the code)."),
    ("relations", "Construct exact equalities, ties, coincidences, empty or degenerate cases, and cases just on "
                  "either side of every comparison in the code."),
    ("scale", "Stress the suspect running time or memory: the largest allowed sizes and worst-case shapes "
              "(every size parameter at its maximum at once, strings with very long common prefixes, long chains, "
              "many equal values, deep recursion). Only a clear time-limit failure counts."),
]

TASK = """A solution to the problem below is believed to be WRONG, but it agreed with the correct
solution on {tests} random tests (tiny random tests, boundary tests and a few maximum-size tests).
Find a VALID input on which it fails: wrong answer, runtime error, or more than {tl3} seconds of
CPU time (the limit is {tl} s; only clear time-limit failures count).

Your reply is cut off after {reply} tokens, so put the answer FIRST. Think silently; do not write
a long analysis. START your reply with EITHER
- the test itself in one ```text block (only if it is short), OR
- a generator in one ```python block: `python gen.py SEED` prints one test
  (use random.Random(SEED)); we will try {seeds} seeds. Use this for large tests.
AFTER the block, at most 3 sentences: the concrete bug (line, condition, overflow, precision,
complexity...) and why the test triggers it.
The test must satisfy every constraint and guarantee of the statement.

PROBLEM STATEMENT:
{statement}

CORRECT SOLUTION:
{reference}

SOLUTION TO BREAK ({name}):
{solution}

ANGLE FOR THIS ATTEMPT - {angle}: {angle_text}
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
    rc = ref.cpu if ref.cpu is not None else ref.wall
    sc = sol.cpu if sol.cpu is not None else sol.wall
    speed = (f"\nTime: the target used {sc:.2f}s CPU, the correct solution {rc:.2f}s "
             f"(limit {s.p.time_limit}s; a time-limit hack needs > {s.p.time_limit * 3:.1f}s). "
             f"Memory: target {sol.mem_mb or 0:.0f} MB, correct {ref.mem_mb or 0:.0f} MB (limit {s.p.memory_mb} MB).")
    return (f"correct solution: {ref.short()} output: {cut(ref.stdout)!r}\n"
            f"your target: {sol.short()} output: {cut(sol.stdout)!r}" + speed)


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
    return False, ("No ```text test and no ```python generator found: your reply was probably cut off by a "
                   "long analysis. Reply with ONLY the code block this time, no explanation.")


def _summary(k: int, angle: str, text: str, fb: str) -> str:
    """One compact line block per failed attempt instead of the whole conversation."""
    import re
    prose = re.sub(r"```.*?(```|$)", " ", text, flags=re.S)
    prose = " ".join(prose.split())[:240]
    lit = llm.code_blocks(text, "text")
    if lit:
        shown = "test: " + " / ".join(lit[-1].strip().splitlines()[:4])[:160]
    elif llm.last_python(text):
        shown = "a generator"
    else:
        shown = "no test"
    return f"{k}. [{angle}] {prose or '(no explanation)'} -> {shown}\n   result: {' '.join(fb.split())[:420]}"


def targeted_search(s: Session, log=print, attempts: int = ATTEMPTS):
    """Each attempt is a fresh, compact request: task + angle + a short summary of earlier
    failed attempts (not the whole history), so the input does not grow with every try."""
    if not llm.available() or s.tools is None:
        return
    ref_code = s.p.reference.path.read_text(encoding="utf-8", errors="replace")
    for sid in list(s.open_solutions()):
        prog = s.p.solutions[sid]
        stats = StressStats()
        code = prog.path.read_text(encoding="utf-8", errors="replace")
        tried: list[str] = []
        before = llm.usage()
        stop_all = False
        for k in range(attempts):
            angle, angle_text = ANGLES[k % len(ANGLES)]
            task = TASK.format(reply=REPLY_TOKENS, angle=angle, angle_text=angle_text, tests=s.tests_total,
                               tl=s.p.time_limit, tl3=s.p.time_limit * 3, seeds=GEN_SEEDS,
                               statement=s.p.statement, reference=ref_code, name=prog.path.name, solution=code)
            if tried:
                task += ("\nEARLIER ATTEMPTS THAT FAILED (do not repeat them; use what they show):\n"
                         + "\n".join(tried) + "\n")
            msgs = [{"role": "system", "content": "You are an expert at breaking competitive programming solutions."},
                    {"role": "user", "content": task}]
            try:
                text = llm.chat(msgs, tag=f"{s.p.tid}-{sid}:targeted{k + 1}", max_tokens=REPLY_TOKENS)
            except llm.QuotaError as e:
                log(f"  targeted: Qwen quota reached, stopping targeted search ({e})")
                stop_all = True
                break
            except llm.LLMError as e:
                log(f"  targeted {s.p.tid}-{sid}: LLM error {e}")
                break
            hacked, fb = _attempt(s, sid, text, stats)
            if hacked:
                log(f"  targeted {s.p.tid}-{sid}: hacked on attempt {k + 1} ({angle})")
                break
            log(f"  targeted {s.p.tid}-{sid}: attempt {k + 1} ({angle}) failed: {fb.splitlines()[0][:90]}")
            tried.append(_summary(k + 1, angle, text, fb))
        after = llm.usage()
        _add_tokens(f"{s.p.tid}-{sid}", after["in"] - before["in"], after["out"] - before["out"])
        if stop_all:
            return
