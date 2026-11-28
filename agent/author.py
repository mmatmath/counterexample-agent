"""The model writes validate.py, gen.py and (if needed) checker.py for a new problem.

Order and self-checks:
 1. validate.py (statement only, written before and independently of the generator):
    must accept every statement sample and reject the invalid inputs the model
    wrote together with it.
 2. gen.py: every mode must run, and its tests must pass the validator.
 3. checker: the model says EXACT or writes checker.py; the checker must accept the
    reference output and the sample outputs. If sample outputs differ from the
    reference output, a checker is required.
Each script gets at most 2 repair rounds with concrete feedback.
"""
from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path

from . import llm
from .problem import Problem
from .tools import Tools, install_llm_tools, normalize, WORK
from .runner import run_script

MAX_REPAIRS = 2

SYSTEM = ("You are an expert competitive programmer who writes test tooling. "
          "Follow the requested output format exactly. Use only the Python standard library.")

VALIDATOR_TASK = """Write validate.py for the problem below.

Contract: the program reads ONE test from stdin. Exit with code 0 if the test is valid.
Otherwise print the reason to stderr and exit with code 1 (e.g. sys.exit("reason")).

Be strict - an invalid test is worthless for us:
- exact structure: number of lines, number of tokens on each line, single spaces between tokens,
  lines separated by "\\n" (a single trailing newline is allowed, nothing else extra);
- integers written canonically (optional '-', no leading zeros, no '+') unless the statement's own
  examples use another form;
- every range, every relation between values, and every "it is guaranteed that ..." condition
  (sortedness, distinctness, connectivity, realizability, simple polygon, etc.);
- the TOTAL input size limit if the statement gives one (e.g. "input size does not exceed 1 MB" ->
  reject more than 1000000 bytes), and per-token length limits (e.g. "at most 5000 digits");
- implicit requirements of the objects named in the statement, e.g. a polygon is a SIMPLE polygon
  (no self-intersections, no repeated vertices, no three consecutive collinear vertices), a tree is
  connected with n-1 edges, a permutation has distinct values, a graph has no self-loops unless allowed;
- if the statement is ambiguous, choose the STRICTEST reading.
It must run in a few seconds on the largest allowed input (avoid O(n^2) on huge n when a
faster check exists; if an exact check is infeasible, reject unless a sufficient condition holds).

After the code block, give 3 INVALID test inputs, each in its own ```text block, each one breaking
a different, subtle rule (not just garbage).

Reply format: one ```python block with validate.py, then the three ```text blocks.

PROBLEM STATEMENT:
{statement}
"""

GEN_TASK = """Write gen.py, a random test generator for the problem below.

Contract: `python gen.py SEED MODE` prints ONE test to stdout in the exact input format.
- Deterministic for a given SEED: use rnd = random.Random(SEED), no other randomness.
- MODE is one of:
  small - tiny tests (sizes 1..8, small values, many repeats and ties) to find wrong answers
          by comparison with a correct solution; vary the shape a lot between seeds;
  edge  - boundary cases: minimum and maximum of every parameter, equal values, extreme values,
          degenerate structures allowed by the statement; for strings also: one string being a
          prefix of another, long shared prefixes, a single repeated letter; vary between seeds;
  max   - WORST-CASE tests to expose slow or memory-hungry solutions: put EVERY size parameter
          at its maximum at the same time (count of items AND length of each string AND
          magnitude of each number), and choose a heavy structure: strings sharing very long
          common prefixes, many equal values, long chains/paths, deep nesting. Vary the shape
          between seeds. Must be produced in under 5 seconds and must NOT exceed the total input
          size limit stated in the statement (e.g. 1 MB means at most 1000000 bytes).
- EVERY test must satisfy all constraints and guarantees of the statement (strictest reading).
  Construct guaranteed structures directly (e.g. connected graph = random tree + extra edges,
  realizable data = simulate the underlying process) instead of generating and hoping.
- Print with "\\n" line endings, single spaces between tokens.

Reply with exactly one ```python block.

PROBLEM STATEMENT:
{statement}

A CORRECT SOLUTION (shows how the input is read):
{reference}
"""

CHECKER_TASK = """Decide how to judge outputs for the problem below.

If the correct output is unique and comparing whitespace-separated tokens exactly is enough,
reply with the single word EXACT.

Otherwise (several correct answers are allowed, "print any", floating point tolerance, etc.)
write checker.py. Contract: `python checker.py INPUT_FILE OUTPUT_FILE REFERENCE_FILE`
exits 0 if OUTPUT_FILE is a correct answer for INPUT_FILE, and exits 1 with a reason on stderr
otherwise. REFERENCE_FILE contains the output of a correct solution: use it for values that
must be optimal (e.g. the optimal length/cost) instead of recomputing them when that is hard.
Check everything the statement requires of the output. Never crash on malformed output:
treat it as wrong (exit 1). Reply with one ```python block, then give 2 WRONG outputs for the
FIRST example input of the statement, each in its own ```text block: plausible near-misses
(e.g. a non-optimal answer, a broken move, an off-by-one value), not garbage. Your checker
must reject both.
{extra}
PROBLEM STATEMENT:
{statement}

A CORRECT SOLUTION:
{reference}
"""


def _ask(task: str, tag: str, history: list[dict] | None = None, max_tokens: int = 5000) -> tuple[str, list[dict]]:
    msgs = history or [{"role": "system", "content": SYSTEM}, {"role": "user", "content": task}]
    text = llm.chat(msgs, tag=tag, max_tokens=max_tokens)
    return text, msgs + [{"role": "assistant", "content": text}]


def _feedback(history, msg) -> list[dict]:
    return history + [{"role": "user", "content": msg + "\nReply with the corrected full script in one ```python block."}]


def _validate_with(code: str, test: bytes) -> tuple[bool, str]:
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "validate.py"
        p.write_text(code, encoding="utf-8")
        r = run_script(p, [], stdin=test, timeout=30)
    if r.status == "OK":
        return True, ""
    return False, (r.stderr.decode(errors="replace").strip()[-300:] or r.short())


def author_validator(p: Problem, log) -> str | None:
    text, hist = _ask(VALIDATOR_TASK.format(statement=p.statement), f"{p.tid}:validator")
    for attempt in range(MAX_REPAIRS + 1):
        code = llm.last_python(text)
        if not code:
            problems = ["no ```python block in the reply"]
        else:
            invalid = [normalize(b.encode()) for b in llm.code_blocks(text, "text")][:3]
            problems = []
            for i, (inp, _) in enumerate(p.samples, 1):
                ok, why = _validate_with(code, normalize(inp.encode()))
                if not ok:
                    problems.append(f"statement sample {i} is valid but was rejected: {why}\n{inp[:300]}")
            accepted = []
            for i, bad in enumerate(invalid, 1):
                ok, _ = _validate_with(code, bad)
                if ok:
                    accepted.append(f"your invalid example {i} was ACCEPTED (fix the validator, or the example "
                                    f"if it is actually valid):\n{bad.decode(errors='replace')[:300]}")
            # The model's "invalid" examples are sometimes valid (e.g. contradictory data the statement
            # allows). One disputed example is tolerated when the samples pass.
            if len(accepted) == 1 and len(invalid) >= 2 and not problems:
                log(f"  author: validator accepts 1 of {len(invalid)} 'invalid' examples; tolerated")
            else:
                problems.extend(accepted)
            if not p.samples and not invalid:
                problems.append("no statement samples and no invalid examples to check against")
        if not problems:
            log(f"  author: validator ok (attempt {attempt + 1})")
            return code
        log(f"  author: validator problems: {problems[0][:120]}")
        if attempt == MAX_REPAIRS:
            break
        text, hist = _ask("", f"{p.tid}:validator-fix", _feedback(hist, "Problems found:\n- " + "\n- ".join(problems)))
    return None


GEN_REPAIRS = 3
GEN_SEEDS = {"small": range(1, 9), "edge": range(1, 7), "max": range(1, 3)}


def _explain(r, mode: str) -> str:
    if r.status == "TL":
        return (f"timed out after {r.wall:.0f}s - probably an infinite loop (e.g. trying to draw more distinct "
                f"values than exist for the chosen size, or rejection sampling that never succeeds)")
    if r.status == "OL":
        return "printed more than 64 MB of output - far beyond any allowed input size"
    if r.status != "OK":
        return f"crashed: {r.stderr.decode(errors='replace')[-300:]}"
    return "printed nothing to stdout"


def author_generator(p: Problem, val_code: str, log) -> tuple[str | None, list[str]]:
    """Returns (code, disabled modes). A mode is usable when at least half of its probe seeds
    give valid tests; on the last attempt a generator with usable small or edge mode is kept
    and its broken modes are switched off."""
    task = GEN_TASK.format(statement=p.statement, reference=p.reference.path.read_text(encoding="utf-8", errors="replace"))
    text, hist = _ask(task, f"{p.tid}:gen")
    for attempt in range(GEN_REPAIRS + 1):
        code = llm.last_python(text)
        problems, usable, strong = [], [], []
        if not code:
            problems.append("no ```python block in the reply")
        else:
            with tempfile.TemporaryDirectory() as td:
                g = Path(td) / "gen.py"
                g.write_text(code, encoding="utf-8")
                for mode, seeds in GEN_SEEDS.items():
                    good = fails = 0
                    first = None
                    for s in seeds:
                        r = run_script(g, [str(s), mode], timeout=30 if mode == "max" else 10)
                        issue = None
                        if r.status != "OK" or not r.stdout.strip():
                            issue = _explain(r, mode)
                        else:
                            test = normalize(r.stdout)
                            if p.input_limit and len(test) > p.input_limit:
                                issue = (f"the test is {len(test)} bytes, but the statement limits the whole input "
                                         f"to {p.input_limit} bytes")
                            else:
                                ok, why = _validate_with(val_code, test)
                                if not ok:
                                    issue = (f"the validator rejected the test: {why}\ntest begins with:\n"
                                             f"{test.decode(errors='replace')[:300]}")
                        if issue is None:
                            good += 1
                        else:
                            fails += 1
                            first = first or f"mode {mode} seed {s}: {issue}"
                            if fails >= 2 and r.status in ("TL", "OL"):
                                break  # do not wait for every slow seed
                    if good * 2 >= len(seeds):
                        usable.append(mode)          # good enough to keep at the end
                    if good * 4 >= 3 * len(seeds):
                        strong.append(mode)          # good enough to accept now
                    if first:
                        problems.append(("(minor) " if mode in strong else "") + first)
        if len(strong) == len(GEN_SEEDS):
            log(f"  author: generator ok (attempt {attempt + 1})" + (f", {len(problems)} minor issues" if problems else ""))
            return code, []
        hard = [x for x in problems if not x.startswith("(minor)")]
        log(f"  author: generator problems: {(hard or problems)[0][:120]}")
        if attempt == GEN_REPAIRS:
            if code and ("small" in usable or "edge" in usable):
                off = [m for m in GEN_SEEDS if m not in usable]
                log(f"  author: keeping the generator with modes {usable}, disabled {off}")
                return code, off
            break
        text, hist = _ask("", f"{p.tid}:gen-fix", _feedback(hist, "Problems found:\n- " + "\n- ".join(problems[:4])))
    return None, []


MULTI_ANSWER = re.compile(
    r"(выведите люб\w*|выведите одн\w+ из|любо[йею] из (них|возможных|оптимальных)|люб\w+ из ответов|"
    r"несколько (оптимальных|правильных|возможных|допустимых)|если (таких|ответов|решений) несколько|"
    r"any of them|print any|output any|any (valid|correct|optimal) (answer|solution|one)|"
    r"multiple (correct|valid|possible) (answers|outputs|solutions)|any [a-z ]{0,30}is accepted)", re.I)


def author_checker(p: Problem, gen_code: str, log) -> tuple[bool, str | None]:
    """Returns (ok, checker_code or None for exact comparison)."""
    ref_outs = []
    mismatch = []
    for inp, out in p.samples:
        r = p.reference.run(inp.encode(), timeout=p.time_limit * 3 + 1)
        ref_outs.append(r.stdout)
        if r.stdout.split() != out.encode().split():
            mismatch.append((inp, out, r.stdout.decode(errors="replace")))
    extra = ""
    multi = MULTI_ANSWER.search(p.statement)
    if multi:
        extra = (f"\nNOTE: the statement says \"{multi.group(0)}\": several different outputs can be correct, "
                 "so exact comparison is NOT enough. Write checker.py that accepts EVERY correct output "
                 "(verify the output itself, and compare only the optimal value with REFERENCE_FILE).\n")
    if mismatch:
        inp, out, got = mismatch[0]
        extra = ("\nNOTE: on a statement example the correct solution printed a different output than the "
                 f"statement, so exact comparison is NOT enough.\nInput:\n{inp[:300]}\nStatement output:\n"
                 f"{out[:300]}\nCorrect solution output:\n{got[:300]}\n")
    task = CHECKER_TASK.format(statement=p.statement, extra=extra,
                               reference=p.reference.path.read_text(encoding="utf-8", errors="replace"))
    text, hist = _ask(task, f"{p.tid}:checker")
    for attempt in range(MAX_REPAIRS + 1):
        code = llm.last_python(text)
        if code is None and "EXACT" in text.upper() and not mismatch and not multi:
            log("  author: exact comparison")
            return True, None
        problems = []
        if code is None:
            problems.append("exact comparison is not enough here; write checker.py")
        else:
            cases = [(inp.encode(), out.encode(), ref) for (inp, out), ref in zip(p.samples, ref_outs)]
            with tempfile.TemporaryDirectory() as td:
                g = Path(td) / "gen.py"
                g.write_text(gen_code, encoding="utf-8")
                for s in range(1, 5):
                    r = run_script(g, [str(s), "small"], timeout=10)
                    if r.status == "OK":
                        t = normalize(r.stdout)
                        rr = p.reference.run(t, timeout=p.time_limit * 3 + 1)
                        if rr.status == "OK":
                            cases.append((t, rr.stdout, rr.stdout))
                tools = Tools(Path(td), "llm", g, g, Path(td) / "checker.py")
                tools.checker.write_text(code, encoding="utf-8")
                for t, out, ref in cases:
                    ok, why = tools.judge(t, out, ref)
                    if not ok:
                        problems.append(f"a CORRECT output was rejected: {why}\ninput:\n{t.decode()[:200]}\n"
                                        f"output:\n{out.decode(errors='replace')[:200]}")
                        break
                if cases:
                    ok, _ = tools.judge(cases[0][0], b"", cases[0][2])
                    if ok:
                        problems.append("an EMPTY output was accepted")
                # negative probes: the model's own near-miss wrong outputs for the first sample
                if p.samples and not problems:
                    probes = [normalize(b.encode()) for b in llm.code_blocks(text, "text")][:2]
                    s_in = p.samples[0][0].encode()
                    leaked = []
                    for i, wrong in enumerate(probes, 1):
                        if wrong.split() == ref_outs[0].split():
                            continue  # identical to the reference: not a wrong output
                        ok, _ = tools.judge(s_in, wrong, ref_outs[0])
                        if ok:
                            leaked.append(f"your WRONG output {i} for the first example was ACCEPTED (fix the "
                                          f"checker, or the probe if it is actually correct):\n"
                                          f"{wrong.decode(errors='replace')[:300]}")
                    # a disputed probe is tolerated on the last attempt when the other one is rejected
                    if leaked and not (attempt == MAX_REPAIRS and len(leaked) < len(probes)):
                        problems.extend(leaked)
        if not problems:
            log(f"  author: checker ok (attempt {attempt + 1})")
            return True, code
        log(f"  author: checker problems: {problems[0][:120]}")
        if attempt == MAX_REPAIRS:
            break
        text, hist = _ask("", f"{p.tid}:checker-fix", _feedback(hist, "Problems found:\n- " + "\n- ".join(problems)))
    return False, None


def author_tools(p: Problem, log=print) -> Tools | None:
    if not llm.available():
        log("  author: LLM not configured")
        return None
    before = llm.usage()
    try:
        val = author_validator(p, log)
        if not val:
            return None
        gen, disabled = author_generator(p, val, log)
        if not gen:
            return None
        ok, chk = author_checker(p, gen, log)
        if not ok:
            return None
    except llm.LLMError as e:
        log(f"  author: LLM error: {e}")
        return None
    files = {"validate.py": val, "gen.py": gen}
    if disabled:
        files["modes.json"] = json.dumps({"disabled": disabled})
    if chk:
        files["checker.py"] = chk
    tools = install_llm_tools(p.tid, files)
    after = llm.usage()
    (tools.dir / "meta.json").write_text(json.dumps(
        {"tokens_in": after["in"] - before["in"], "tokens_out": after["out"] - before["out"]}), encoding="utf-8")
    log(f"  author: tokens in {after['in'] - before['in']}, out {after['out'] - before['out']}")
    return tools
