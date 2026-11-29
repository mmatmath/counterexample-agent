"""LLM roles on top of the local judge. Principle: the model never asserts anything — it writes code or
proposes inputs, and only execution decides. Every role is switchable (--roles) for ablations.

  probe   : multi-turn agent with a run() "tool" (text protocol): proposes an input, sees validator /
            author / wrong results, refines.                                   (hypothesis -> run -> fact)
  lens    : N narrow bug-class prompts in parallel; each returns trigger(inp)->bool + gen(seed)->str.
            We check the generator really hits the trigger, then stress it; we also run the BASE generator
            filtered by the trigger (rejection sampling) — the model only describes the condition.
  diverge : the model writes an instrumented copy of the wrong solution that also computes the correct
            value at suspicious places and exits with code 3 when they differ. Fuzzing it turns WA search
            into crash search; diverging inputs are then checked / mutated.
  tle     : hill-climbing over generator seeds and token mutations maximising wrong-solution CPU time.
"""

import json
import os
import random
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from .config import setting
from .execute import compile_program, run
from .llm import extract_code
from . import code_signals
from .mutate import NUM, mutate
from .role_names import ALL_ROLES, CPU_ROLES

LENSES = {
    "bounds": "off-by-one errors, wrong loop bounds, wrong array sizes / indices, inclusive vs exclusive ranges, "
    "array sizes or constants in the code smaller than the constraints allow",
    "overflow": "integer overflow (int vs 64-bit, products, sums over all elements, intermediate values at the "
    "maximum constraints), precision loss with floating point, wrong rounding / integer division of "
    "negative numbers",
    "special": "special and degenerate cases: minimum sizes (n=1, n=2), zero, equal values, all elements equal, "
    "empty answer / impossible case, answer at the very first or last position, duplicates, ties",
    "logic": "a wrong idea of the algorithm itself: an incorrect greedy, a missing case in case analysis, wrong "
    "formula, wrong condition (< vs <=, and vs or), wrong order of operations, handling only a subset "
    "of configurations",
    "state": "state that is not reset or initialised correctly, variables reused between iterations or test cases, "
    "early break/return that skips needed work, reading input incompletely",
    "complexity": "time complexity worse than allowed or deep recursion: find the input SHAPE that maximises the "
    "number of operations of THIS code (nested loops, repeated scans, recursion depth, slow I/O in "
    "Python, quadratic string building)",
}

SYS = (
    "You are a world-class competitive programmer who hacks wrong solutions (Codeforces red). You are concise. "
    "You never guess outputs: you propose inputs and code, and real execution decides."
)


def numbered(code):
    return "\n".join(f"{i + 1:4d}| {l}" for i, l in enumerate(code.splitlines()))


def _short(b, n=300):
    s = b.decode(errors="replace") if isinstance(b, bytes) else str(b)
    s = s.strip()
    return s if len(s) <= n else s[:n] + f"... ({len(s)} chars)"


def first_diff(expected: bytes, got: bytes):
    """Position of the first differing output token: tells the model WHICH part of the answer is wrong."""
    a, b = expected.decode(errors="replace").split(), got.decode(errors="replace").split()
    for i, (x, y) in enumerate(zip(a, b)):
        if x != y:
            return f"first difference at output token #{i + 1}: author '{x[:40]}' vs wrong '{y[:40]}'"
    if len(a) != len(b):
        return f"outputs differ in length: author {len(a)} tokens, wrong {len(b)} tokens"
    return None


_TRACE_RE = re.compile(r"```trace[ \t]*\n\s*(?:line\s*)?(\d+)\s*[: ]\s*([\w, ]+)\n(.*?)```", re.S | re.I)

TRACER = r"""import sys, runpy, json
src, line, names = sys.argv[1], int(sys.argv[2]), sys.argv[3].split(",")
hits = []
def tr(frame, event, arg):
    if len(hits) >= 12:
        sys.settrace(None)
        return None          # enough samples: stop tracing so long loops run at full speed
    if frame.f_code.co_filename == src:
        if event == "line" and frame.f_lineno == line:
            hits.append({n: repr(frame.f_locals.get(n, frame.f_globals.get(n, "<undefined>")))[:80] for n in names})
        return tr
    return None
sys.settrace(tr)
try:
    runpy.run_path(src, run_name="__main__")
except SystemExit:
    pass
finally:
    sys.settrace(None)
    sys.stdout.flush()
    sys.stderr.write("\n@@TRACE@@" + json.dumps(hits))
"""


def trace_values(src, line, names, inp, timeout=10):
    """Values of `names` each time line `line` of a PYTHON solution executes on `inp` (first 12 hits)."""
    import subprocess, sys as _sys, tempfile

    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as f:
        f.write(TRACER)
    try:
        r = subprocess.run(
            [_sys.executable, f.name, os.path.abspath(src), str(line), ",".join(names)],
            input=inp,
            capture_output=True,
            timeout=timeout,
        )
        err = r.stderr.decode(errors="replace")
        if "@@TRACE@@" not in err:
            return "trace failed: " + err[-200:]
        hits = json.loads(err.split("@@TRACE@@")[-1])
        if not hits:
            return f"line {line} was never executed on this input"
        return "; ".join(f"#{i + 1}: " + ", ".join(f"{k}={v}" for k, v in h.items()) for i, h in enumerate(hits))
    except subprocess.TimeoutExpired:
        return "trace timed out"
    finally:
        os.unlink(f.name)


HARNESS_GEN = """import sys, random
{code}
sys.stdout.write(str(gen(int(sys.argv[1]))).strip() + "\\n")
"""

_INPUT_RE = re.compile(r"```(?:input|text|txt|plaintext|in)?[ \t]*\n(.*?)```", re.S)


class Roles:
    def __init__(self, hunter):
        self.h = hunter
        self.cfg, self.llm, self.log = hunter.cfg, hunter.llm, hunter.log
        self.judge, self.prep = hunter.judge, hunter.prep
        self.dir = os.path.join(self.prep.wdir, "roles")
        os.makedirs(self.dir, exist_ok=True)

    # ------------------------------------------------------------------ helpers
    def _ctx(self, sol, with_author=False):
        wrong = open(self.judge.wrongs[sol].src, encoding="utf-8", errors="replace").read()[:15000]
        s = (
            f"=== STATEMENT ===\n{self.h.statement}\n=== END ===\n"
            f"Time limit: {self.judge.tl} s. Constraints summary:\n{self.prep.constraints}\n\n"
            f"=== WRONG SOLUTION ({self.judge.wrongs[sol].lang}, line-numbered) ===\n{numbered(wrong)}\n=== END ===\n"
        )
        if with_author:
            author = open(self.h.task.correct, encoding="utf-8", errors="replace").read()[:12000]
            s += f"\n=== CORRECT (AUTHOR) SOLUTION, for reference ===\n{author}\n=== END ===\n"
        facts = self.h.facts(sol)
        if facts:
            s += "\nFacts already established by running the code:\n" + facts + "\n"
        return s

    def _write(self, name, code):
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(code)
        return path

    def describe_run(self, sol, inp):
        """What the model sees after run(input)."""
        ok, why = self.judge.validate(inp)
        if not ok:
            return "validator: INVALID — " + _short(why, 300) + "\n(solutions were not run; fix the input)", None
        a = self.judge.run_author(inp)
        if not a.ok:
            return f"validator: OK, but the AUTHOR solution failed ({a.status}) — the input is probably invalid.", None
        w = self.judge.run_wrong(sol, inp)
        lines = [
            f"validator: OK",
            f"author: {_short(a.out)}   ({a.time:.2f}s)",
            f"wrong:  {_short(w.out) if w.ok else w.status + ' ' + _short(w.err, 200)}   ({w.time:.2f}s)",
        ]
        if w.ok:
            d = first_diff(a.out, w.out)
            if d:
                lines.append(d)
        return "\n".join(lines), a

    def analyst(self, sol):
        return self.h.llm_hunt(sol)

    def math_review(self, sol):
        from .math_families import family_search
        from .math_review import math_review

        with ThreadPoolExecutor(2) as pool:
            families = pool.submit(family_search, self, sol)
            math_review(self, sol)
            families.result()
        return sol not in self.h.alive

    # ------------------------------------------------------------------ probe
    PROBE_PROMPT = """{ctx}
You are probing the wrong solution experimentally. Each turn: (1) in at most 5 sentences, name the suspicious
line(s) and the input property that should break them; (2) give up to 4 DIFFERENT candidate inputs, each in its own
```input block (complete input file). Do NOT compute expected outputs by hand — I run both programs and the validator
for you. Prefer small inputs; vary the property boldly (extreme, degenerate, contradictory-but-valid cases) instead
of making tiny changes to a failed input.
{tools}{log}"""

    TRACE_HELP = """Tool (the wrong solution is Python): to see variable values while it runs, add a block
```trace
LINE VAR1,VAR2
<complete input>
```
and I return the values each time that line is reached, just BEFORE it executes (first 12 times). Use it to check WHY an input did not break
the code, instead of guessing.
"""

    def probe(self, sol, steps=4, tag_round=0):
        """Linear-context experimental loop: each call sees the task + a compact log of ALL experiments so far
        (input -> validator/author/wrong), never the previous long answers (token cost stays flat per turn)."""
        ctx = self._ctx(sol, with_author=True)
        exp_log = []
        for step in range(steps):
            if sol not in self.h.alive:
                return True
            log = ("\nExperiments so far (none was a counterexample):\n" + "\n".join(exp_log[-16:])) if exp_log else ""
            text = self.llm.chat(
                [
                    {"role": "system", "content": SYS},
                    {
                        "role": "user",
                        "content": self.PROBE_PROMPT.format(
                            ctx=ctx, log=log, tools=self.TRACE_HELP if self.judge.wrongs[sol].lang == "py" else ""
                        ),
                    },
                ],
                temperature=0.7,
                sample=tag_round * 100 + step,
                max_tokens=2500,
                tag=f"{self.h.key(sol)}:probe",
            )
            if self.judge.wrongs[sol].lang == "py":
                for line, names, raw in _TRACE_RE.findall(text)[:2]:
                    inp = raw.strip().encode() + b"\n"
                    vals = trace_values(
                        self.judge.wrongs[sol].src,
                        int(line),
                        [n.strip() for n in names.split(",") if n.strip()][:4],
                        inp,
                    )
                    exp_log.append(f"- trace line {line} [{names.strip()}] on {_short(inp, 80)!r}: {vals[:400]}")
            n_traces = len(_TRACE_RE.findall(text))
            for raw in _INPUT_RE.findall(_TRACE_RE.sub("", text))[:4]:  # trace blocks are not candidate inputs
                if not raw.strip():
                    continue
                inp = raw.strip().encode() + b"\n"
                if self.h.try_input(inp, "probe", [sol]):
                    self.log.event("role", task=self.h.task.id, sol=sol, role="probe", step=step, hacked=True)
                    return True
                desc, _ = self.describe_run(sol, inp)
                exp_log.append(f"- input {_short(inp, 120)!r} -> " + desc.replace("\n", "; ")[:260])
        if exp_log:
            self.h.add_fact(sol, f"{len(exp_log)} hand-made probe inputs did not break it, e.g. " + exp_log[-1][2:200])
        self.log.event(
            "role",
            task=self.h.task.id,
            sol=sol,
            role="probe",
            steps=steps,
            experiments=len(exp_log),
            traces=sum(e.startswith("- trace") for e in exp_log),
            hacked=False,
        )
        return False

    # ------------------------------------------------------------------ lens
    LENS_MULTI_PROMPT = """{ctx}
Go through these bug classes ONE BY ONE:
{classes}

For EACH class that can plausibly occur in the WRONG solution: in 1-3 sentences name the exact lines and the precise
condition on the input under which they misbehave (a predicate, e.g. "N2 > M", "sum exceeds 2^31-1", "n == 1",
"two equal maxima"); remember that the statement may allow contradictory / degenerate / impossible-looking inputs
(answers like -1 or 0 exist for a reason). Then give ONE ```python block for that class that starts with the line
`# class: <name>` and defines exactly two functions (no top-level code that reads stdin):

def trigger(inp: str) -> bool:      # True iff the input satisfies the bug condition
def gen(seed: int) -> str:          # a complete VALID input satisfying trigger(); random.Random(seed) for the rest

Skip classes that clearly cannot occur. Order the blocks from most to least likely."""

    HARNESS = """import sys, random, runpy, io, contextlib
sys.setrecursionlimit(100000)
sys.set_int_max_str_digits(0) if hasattr(sys, "set_int_max_str_digits") else None
{code}

def _base(seed, mode):
    out = io.StringIO()
    sys.argv = [{gen!r}, str(seed), mode]
    with contextlib.redirect_stdout(out):
        try:
            runpy.run_path({gen!r}, run_name="__main__")
        except SystemExit:
            pass
    return out.getvalue()

if __name__ == "__main__":
    seed = int(sys.argv[1]); how = sys.argv[2] if len(sys.argv) > 2 else "gen"
    if how == "gen":
        sys.stdout.write(gen(seed))
    elif how == "trig":   # read a test from stdin, exit 0 iff trigger() holds
        sys.exit(0 if trigger(sys.stdin.read()) else 4)
    else:  # rejection sampling over the base generator
        rnd = random.Random(seed)
        for k in range(400):
            t = _base(seed * 1000 + k, rnd.choice(["tiny", "small", "small", "edge"]))
            try:
                if t.strip() and trigger(t):
                    sys.stdout.write(t); break
            except Exception:
                pass
        else:
            sys.exit(5)
"""

    def lens(self, sol, lenses=None, seconds=None):
        lenses = lenses or list(LENSES)
        seconds = seconds or self.cfg.targeted_seconds
        ctx = self._ctx(sol)
        # ONE request for all bug classes: input tokens are the scarce resource (hourly quota), output is cheap.
        classes = "\n".join(f"  [{l}] {LENSES[l]}" for l in lenses)
        p = self.LENS_MULTI_PROMPT.format(ctx=ctx, classes=classes)
        text = self.llm.chat(
            [{"role": "system", "content": SYS}, {"role": "user", "content": p}],
            temperature=0.6,
            sample=0,
            max_tokens=9000,
            tag=f"{self.h.key(sol)}:lens",
        )
        blocks = re.findall(r"```(?:python|py)\s*\n(.*?)```", text, flags=re.S)
        answers = []
        for i, code in enumerate(blocks):
            m = re.search(r"#\s*class:\s*(\w+)", code)
            answers.append((m.group(1) if m and m.group(1) in LENSES else f"c{i}", code))
        scored = []
        base_gen = os.path.join(self.prep.wdir, "gen.py")
        for l, code in answers:
            if not code or "def trigger" not in code or "def gen" not in code:
                continue
            prog = self._compile_harness(f"lens_{sol}_{l}", code, base_gen)
            if prog is None:
                continue
            q = self._check_lens(prog)
            scored.append((q["hit"], l, prog, q))
            self.log.event("role", task=self.h.task.id, sol=sol, role="lens", lens=l, **q)
        scored.sort(key=lambda x: -x[0])
        for hit, l, prog, q in scored:
            if sol not in self.h.alive:
                return True
            if q["valid"] > 0 and hit > 0:  # the model's own generator works -> stress it
                self.h.stress(prog, ("gen",), seconds, f"lens_{l}", [sol], gen_args=lambda s: (str(s), "gen"))
            if sol in self.h.alive and os.path.exists(base_gen):  # rejection sampling with the base generator
                self.h.stress(prog, ("rej",), seconds / 2, f"lens_rej_{l}", [sol], gen_args=lambda s: (str(s), "rej"))
            if sol in self.h.alive:
                self.h.add_fact(
                    sol,
                    f"bug class '{l}': condition from the model was tested on generated inputs "
                    f"(valid {q['valid']}/{q['n']}, condition hit {q['hit']}/{q['n']}) — no failure",
                )
        return sol not in self.h.alive

    def _compile_harness(self, name, code, base_gen):
        src = self.HARNESS.format(code=code, gen=base_gen)
        path = self._write(name + ".py", src)
        try:
            return compile_program(path, os.path.join(self.dir, "build"), name)
        except Exception:
            return None

    def _check_lens(self, prog, n=5):
        valid = hit = 0
        for s in range(1, n + 1):
            g = run(prog, b"", tl=10, ml_mb=2048, args=(str(s), "gen"))
            if not g.ok or not g.out.strip():
                continue
            if self.judge.validate(g.out)[0]:
                valid += 1
                if run(prog, g.out, tl=10, ml_mb=2048, args=(str(s), "trig")).ok:
                    hit += 1  # the model's generator really produces inputs satisfying its own condition
        return {"n": n, "valid": valid, "hit": hit}

    # ------------------------------------------------------------------ diverge
    DIVERGE_PROMPT = """{ctx}
Task: produce an INSTRUMENTED copy of the WRONG solution, in the same language ({lang}).
1. First find where the wrong solution deviates from a correct algorithm (compare with the author solution).
2. The instrumented copy must behave EXACTLY like the wrong solution (same output, same state), but at every
   suspicious place it must ALSO compute what a correct program would compute there (a shadow value / shadow
   check, using wider types or the correct formula/condition), and if the shadow value differs from the value the
   wrong code actually uses, it must immediately print "DIVERGE <line> <short reason>" to stderr and exit with
   code 3. Put such checks at ALL suspicious places (bounds, overflow, conditions, special cases).
   For array indices, check bounds explicitly before the access (shadow check) instead of relying on a crash.
3. Do not change the normal output of the program. Output the full program in one ```{fence} block."""

    def diverge(self, sol, seconds=None):
        seconds = seconds or self.cfg.targeted_seconds * 2
        w = self.judge.wrongs[sol]
        lang = w.lang
        fence = {"cpp": "cpp", "c": "c", "py": "python", "java": "java"}.get(lang, "cpp")
        if lang == "java":
            return False
        p = self.DIVERGE_PROMPT.format(ctx=self._ctx(sol, with_author=True), lang=lang, fence=fence)
        prefer = ("cpp", "c++") if lang in ("cpp", "c") else ("python", "py")
        for attempt in range(2):
            text = self.llm.chat(
                [{"role": "system", "content": SYS}, {"role": "user", "content": p}],
                temperature=0.4 + 0.2 * attempt,
                sample=attempt,
                tag=f"{self.h.key(sol)}:diverge",
            )
            _, code = extract_code(text, prefer=prefer)
            if not code:
                continue
            ext = ".cpp" if lang in ("cpp", "c") else ".py"
            path = self._write(f"div_{sol}_{attempt}{ext}", code)
            try:
                prog = compile_program(path, os.path.join(self.dir, "build"), f"div{sol}")
            except Exception:
                continue
            if self._diverge_stress(sol, prog, seconds):
                return True
        return sol not in self.h.alive

    def _diverge_stress(self, sol, prog, seconds):
        """Fuzz the instrumented program; exit code 3 = shadow divergence. Diverging inputs are checked
        directly and then mutated (they already reach the buggy state)."""
        gen = self.h.gen
        if gen is None:
            return False
        deadline = time.time() + seconds
        seeds, n, faithful_bad, div = [], 0, 0, 0
        rnd = random.Random(7)
        seed = 10**6

        def job(s):
            mode = ("tiny", "small", "edge", "max")[s % 4]
            if seeds and rnd.random() < 0.5:
                inp = mutate(rnd.choice(seeds), rnd)
            else:
                g = run(gen, b"", tl=10, ml_mb=2048, args=(str(s), mode))
                inp = g.out if g.ok else b""
            if not inp.strip():
                return None
            r = run(prog, inp, tl=self.judge.tl * 3, ml_mb=self.judge.ml)
            return inp, r

        with ThreadPoolExecutor(self.cfg.workers) as ex:
            while time.time() < deadline and sol in self.h.alive:
                batch = list(ex.map(job, range(seed, seed + self.cfg.workers * 2)))
                seed += self.cfg.workers * 2
                for res in batch:
                    if res is None:
                        continue
                    inp, r = res
                    n += 1
                    if r.rc == 3 or b"DIVERGE" in r.err:
                        if not self.judge.validate(inp)[0]:
                            continue
                        div += 1
                        if self.h.try_input(inp, "diverge", [sol]):
                            break
                        if len(seeds) < 200:
                            seeds.append(inp)
                    elif r.ok:
                        # faithfulness check: when no divergence, output must equal the wrong solution's output
                        if n % 25 == 0:
                            wv = self.judge.run_wrong(sol, inp)
                            if wv.ok and wv.out.split() != r.out.split():
                                faithful_bad += 1
        self.log.event(
            "role",
            task=self.h.task.id,
            sol=sol,
            role="diverge",
            tests=n,
            diverged=div,
            unfaithful=faithful_bad,
            hacked=sol not in self.h.alive,
        )
        if sol in self.h.alive:
            self.h.add_fact(
                sol,
                (
                    f"instrumented copy (shadow checks) diverged on {div}/{n} fuzzed inputs, "
                    f"but the final answers stayed equal"
                    if div
                    else f"instrumented copy (shadow checks) never diverged on {n} fuzzed inputs"
                ),
            )
        return sol not in self.h.alive

    # ------------------------------------------------------------------ worst (structural TLE/MLE/RE search)
    WORST_PROMPT = """{ctx}
Goal: find the input STRUCTURE that makes THIS wrong solution as slow as possible (or blow its memory / recursion
depth), while the input stays valid. Random maximal inputs were NOT enough (see facts), so the worst case needs a
specific shape: e.g. many equal/long common prefixes, many shortest paths / layered graphs, deep chains, sorted or
adversarial orders, values that make a loop run longest, repeated queries hitting the slow branch, no early exit.

1. Count how many operations each loop/recursion of the WRONG code performs as a function of the input, and
   name the shape that maximises it (give the formula).
2. Write ONE ```python block defining:

PARAMS = {{"name": [low, high], ...}}   # 1-4 INTEGER knobs of the shape (sizes, lengths, widths, ...)
def gen(seed: int, **p) -> str:
    # build a VALID input of that shape from the knob values (respect ALL constraints, incl. totals),
    # return the whole input as one string (use lists + join, it must run in < 3 s)

Several knob combinations will be searched automatically, so expose the trade-offs as knobs instead of fixing them.
Known worst-case structures to choose from (use those meaningful for THIS problem): all equal values; sorted / reverse sorted; organ-pipe and sawtooth; many duplicates of few values; values at the bounds (0, 1, max, max-1, -max) and sums that overflow 32 bits; path/bamboo graphs and trees (deep recursion), star (huge degree), complete or dense graphs, long cycles, many components of size 1; a single long string of one letter, 'abab...' periodic strings, Fibonacci / Thue-Morse strings (break polynomial hashing mod 2^64); keys that are multiples of a large prime such as 107897 or 126271 (collide in std::unordered_map / unordered_set); inputs that make the answer extreme (maximal / zero / impossible); the maximal number of test cases with the maximal total size.
"""

    WORST_HARNESS = """import sys, json, random
sys.setrecursionlimit(100000)
{code}
if __name__ == "__main__":
    if sys.argv[1] == "params":
        print(json.dumps(PARAMS))
    else:
        sys.stdout.write(gen(int(sys.argv[1]), **json.loads(sys.argv[2])))
"""

    def worst(self, sol, seconds=None, shapes=2):
        seconds = seconds or self.cfg.targeted_seconds * 3
        ctx = self._ctx(sol)
        prompt = self.WORST_PROMPT.format(ctx=ctx) + (
            f"\n\nGive {shapes} DIFFERENT candidate shapes (different hypotheses about the slow path), each as its own "
            f"complete ```python block with its own PARAMS and gen. Keep the analysis SHORT (at most 15 lines in "
            f"total) — the code blocks are what matters. Knob ranges must be real ranges (low < high), not pinned."
        )
        msgs = [{"role": "system", "content": SYS}, {"role": "user", "content": prompt}]
        text = self.llm.chat(msgs, temperature=0.6, sample=0, max_tokens=12000, tag=f"{self.h.key(sol)}:worst")
        codes = re.findall(r"```(?:python|py)\s*\n(.*?)```", text, flags=re.S)
        if not codes:  # the model reasoned until the length limit -> ask for the code only (cheap: output tokens)
            msgs += [
                {"role": "assistant", "content": text[-6000:]},
                {"role": "user", "content": "Now output ONLY the code blocks (PARAMS + gen) for your best shapes."},
            ]
            text = self.llm.chat(msgs, temperature=0.3, sample=1, max_tokens=6000, tag=f"{self.h.key(sol)}:worst_code")
            codes = re.findall(r"```(?:python|py)\s*\n(.*?)```", text, flags=re.S)
        progs = []
        for i, code in enumerate(codes[: shapes + 1]):
            if not code or "PARAMS" not in code or "def gen" not in code:
                continue
            got = self._worst_program(sol, i, code, msgs)
            if got:
                progs.append(got)
        best_overall = 0.0
        per = seconds / max(1, len(progs))
        for prog, params in progs:
            if sol not in self.h.alive:
                break
            best_overall = max(best_overall, self._param_search(sol, prog, params, per))
        self.log.event(
            "role",
            task=self.h.task.id,
            sol=sol,
            role="worst",
            shapes=len(progs),
            best_time=round(best_overall, 3),
            threshold=self.judge.tle_limit,
            hacked=sol not in self.h.alive,
        )
        if sol in self.h.alive and progs:
            self.h.add_fact(
                sol,
                f"structured worst-case search ({len(progs)} shapes proposed by the model) reached "
                f"{best_overall:.2f}s, threshold {self.judge.tle_limit:.2f}s",
            )
        return sol not in self.h.alive

    def _worst_program(self, sol, i, code, msgs, repairs=2):
        """Compile a shape generator and SELF-CHECK it: the upper corner and a random point of the knob space must
        give inputs our validator accepts. Validator errors go back to the model (like for every other artifact)."""
        for attempt in range(repairs + 1):
            path = self._write(f"worst_{sol}_{i}_{attempt}.py", self.WORST_HARNESS.format(code=code))
            err = None
            try:
                prog = compile_program(path, os.path.join(self.dir, "build"), f"worst{sol}")
                r = run(prog, b"", tl=10, args=("params",))
                params = {}
                for k, v in json.loads(r.out).items():
                    lo, hi = int(v[0]), int(v[1])
                    params[k] = [min(lo, hi), max(lo, hi)]
                rnd = random.Random(attempt)
                probes = [{k: v[1] for k, v in params.items()}, {k: rnd.randint(*v) for k, v in params.items()}]
                for p in probes:
                    g = run(prog, b"", tl=15, ml_mb=4096, args=("1", json.dumps(p)))
                    if not g.ok or not g.out.strip():
                        err = f"gen({p}) crashed: {g.err.decode(errors='replace')[-400:]}"
                        break
                    ok, why = self.judge.validate(g.out)
                    if not ok:
                        err = f"gen({p}) produced an INVALID input: {why.strip()[-300:]}; input starts {g.out[:150]!r}"
                        break
                if err is None:
                    return prog, params
            except Exception as e:
                err = f"harness error: {e!r}"
            if attempt == repairs:
                break
            fix = msgs + [
                {"role": "assistant", "content": f"```python\n{code}\n```"},
                {
                    "role": "user",
                    "content": f"Running it failed: {err}\nFix it (keep the same shape idea). "
                    f"Output only the corrected ```python block.",
                },
            ]
            text = self.llm.chat(
                fix, temperature=0.3, sample=attempt, max_tokens=5000, tag=f"{self.h.key(sol)}:worst_fix"
            )
            blocks = re.findall(r"```(?:python|py)\s*\n(.*?)```", text, flags=re.S)
            if not blocks:
                break
            code = blocks[0]
        self.log.event("role_artifact_failed", task=self.h.task.id, sol=sol, what="worst_gen", err=(err or "")[:200])
        return None

    def _param_search(self, sol, prog, params, seconds):
        """Random search + hill climbing over integer knobs; fitness = wrong CPU time on a valid input that the
        author solves within the slack. Starts from the upper corner (usually the worst)."""
        rnd = random.Random(5)
        names = list(params)
        deadline = time.time() + seconds

        def clamp(p):
            return {k: max(params[k][0], min(params[k][1], int(v))) for k, v in p.items()}

        def evaluate(p, seed):
            g = run(prog, b"", tl=15, ml_mb=4096, args=(str(seed), json.dumps(p)))
            if not g.ok or not g.out.strip() or not self.judge.validate(g.out)[0]:
                return -1.0, None
            a, _ = self.judge.author_ok(g.out)
            if a is None:
                return -1.0, None
            w = self.judge.run_wrong(sol, g.out)
            if w.status != "OK":
                self.h.try_input(g.out, "worst", [sol])
                return 1e9, g.out
            return w.time, g.out

        cands = [clamp({k: params[k][1] for k in names})]
        cands += [clamp({k: rnd.randint(*params[k]) for k in names}) for _ in range(5)]
        best_t, best_p, seed = -1.0, None, 0
        with ThreadPoolExecutor(max(2, min(8, self.cfg.workers))) as ex:
            while time.time() < deadline and sol in self.h.alive:
                seed += 1
                res = list(ex.map(lambda p: (evaluate(p, seed), p), cands))
                for (t, inp), p in res:
                    if t > best_t:
                        best_t, best_p = t, p
                        if inp is not None and t < 1e9:
                            self.h.offer_candidate(sol, inp, t, "worst")
                if best_p is None:
                    cands = [clamp({k: rnd.randint(*params[k]) for k in names}) for _ in range(6)]
                    continue
                cands = []
                for _ in range(6):  # neighbours of the best: scale one or two knobs
                    q = dict(best_p)
                    for k in rnd.sample(names, min(len(names), rnd.randint(1, 2))):
                        lo, hi = params[k]
                        q[k] = rnd.choice(
                            [
                                q[k] * rnd.choice([0.5, 0.8, 1.25, 2]),
                                rnd.randint(lo, hi),
                                hi,
                                lo,
                                q[k] + rnd.randint(-3, 3),
                            ]
                        )
                    cands.append(clamp(q))
        return max(best_t, 0.0)

    # ------------------------------------------------------------------ randomized
    RANDOMIZED_PROMPT = """{ctx}
The WRONG solution uses randomness: {signal}.
A randomized solution counts as broken only if it fails on EVERY run (the judge runs it once, our checker runs it
again). So look for inputs on which the random part fails with probability close to 1, e.g.: the answer is a single
rare candidate among very many (random sampling / a fixed number of random tries misses it); adversarial orders for a
random pivot or a random-restart heuristic; many equal keys or collisions for random hashing; the maximal input size
so that a fixed iteration budget is too small. With a FIXED seed the run is deterministic: then think which inputs
make that particular pseudo-random sequence fail (the seed and the generator are in the code).
{facts}
1. In at most 8 lines: which random decision can go wrong and what input structure makes it fail almost always.
2. Write ONE ```python block defining:

PARAMS = {{"name": [low, high], ...}}   # 1-4 INTEGER knobs of the structure (sizes, counts, how rare the answer is)
def gen(seed: int, **p) -> str:
    # build a VALID input of that structure, return the whole input as one string (it must run in < 3 s)
"""

    def randomized(self, sol, seconds=None, runs=5):
        """Inputs on which a randomized wrong solution fails in ALL `runs` runs. CPU first (generator and corpus
        inputs ranked by failure rate), then knob search over model-written generators of rare-answer structures."""
        w = self.judge.wrongs[sol]
        sig = code_signals.randomness(open(w.src, encoding="utf-8", errors="replace").read(), w.lang)
        if not sig.found:
            return False
        seconds = seconds or self.cfg.targeted_seconds * 2
        self.log.event("role", task=self.h.task.id, sol=sol, role="randomized", signal=sig.describe())
        best = self._failure_rate_search(sol, self._randomized_seeds(), seconds / 2, runs)
        if sol in self.h.alive and self.llm:
            facts = (f"The most fragile input found so far fails in {best[0]}/{runs} runs." if best[0] else
                     "No generator or corpus input made it fail even once.")
            prompt = self.RANDOMIZED_PROMPT.format(ctx=self._ctx(sol), signal=sig.describe(), facts=facts)
            for prog, params in self._shape_programs(sol, prompt, "randomized"):
                if sol not in self.h.alive:
                    break
                found = self._failure_rate_search(sol, self._knob_inputs(prog, params), seconds / 2, runs)
                best = max(best, found, key=lambda r: r[0])
        if sol in self.h.alive and best[0]:
            self.h.add_fact(sol, f"randomness: the most fragile valid input fails in {best[0]}/{runs} runs "
                                 f"(a hack needs {runs}/{runs})")
        return sol not in self.h.alive

    def _randomized_seeds(self):
        """Candidate inputs for the failure-rate search: the shared corpus, then generator tests of every mode."""
        yield from list(self.h.corpus)[:40]
        if self.h.gen is None:
            return
        for s in range(3 * 10**6, 3 * 10**6 + 200):
            g = run(self.h.gen, b"", tl=10, ml_mb=2048, args=(str(s), ("small", "edge", "max")[s % 3]))
            if g.ok and g.out.strip():
                yield g.out

    def _failure_rate(self, sol, inp, runs):
        """How many of `runs` runs of the wrong solution fail on a valid input (None if the input is not valid)."""
        if not inp.strip() or not self.judge.validate(inp)[0]:
            return None
        a, _ = self.judge.author_ok(inp)
        if a is None:
            return None
        fails = 0
        for k in range(runs):
            if self.judge.verdict(sol, inp, a)[0]:
                fails += 1
            elif fails == 0 and k >= 1:   # passed twice in a row from the start: not fragile, save the runs
                return 0
        return fails

    def _failure_rate_search(self, sol, inputs, seconds, runs):
        """Rank inputs by failure rate; an input that fails in every run goes to the normal confirmation."""
        deadline = time.time() + seconds
        width = max(2, min(8, self.cfg.workers))
        best = (0, None)

        def check(batch, ex):
            nonlocal best
            for inp, rate in zip(batch, ex.map(lambda x: self._failure_rate(sol, x, runs), batch)):
                if rate is None:
                    continue
                if rate == runs:
                    self.h.try_input(inp, "randomized", [sol])
                if rate > best[0]:
                    best = (rate, inp)

        with ThreadPoolExecutor(width) as ex:
            batch = []
            for inp in inputs:
                if time.time() > deadline or sol not in self.h.alive:
                    break
                batch.append(inp)
                if len(batch) == width:
                    check(batch, ex)
                    batch = []
            if batch and sol in self.h.alive:
                check(batch, ex)
        return best

    def _knob_inputs(self, prog, params, count=60):
        """Inputs of a knob generator: the upper corner first, then random knob values."""
        rnd = random.Random(17)
        for i in range(count):
            p = {k: (v[1] if i == 0 else rnd.randint(*v)) for k, v in params.items()}
            g = run(prog, b"", tl=15, ml_mb=4096, args=(str(i + 1), json.dumps(p)))
            if g.ok and g.out.strip():
                yield g.out

    # ------------------------------------------------------------------ recursion
    RECURSION_PROMPT = """{ctx}
The WRONG solution is recursive: {signal}.
Find a VALID input that makes this recursion as expensive as possible:
- deep: the recursion depth follows the input (a long chain / path / sorted order / nested structure). A depth of
  10^5..10^6 overflows the stack in C++ or exceeds Python's recursion limit (default 1000) -> runtime error;
- branching without memoization: if the recursive calls overlap (the same subproblem is solved again and again),
  the number of calls grows exponentially -> time limit. Divide and conquer on DISJOINT halves does not blow up.
{facts}
1. In at most 8 lines: which recursive function, how its depth and its number of calls depend on the input, and
   the shape that maximises them (give the formula).
2. Write ONE ```python block defining:

PARAMS = {{"name": [low, high], ...}}   # 1-4 INTEGER knobs of the shape (chain length, branching, sizes)
def gen(seed: int, **p) -> str:
    # build a VALID input of that shape, return the whole input as one string (it must run in < 3 s)
"""

    def recursion(self, sol, seconds=None):
        """Recursion-specific worst case: the model writes knob generators of deep / overlapping recursion shapes,
        the knobs are searched for the slowest run; a crash (stack overflow, RecursionError) is tried as a hack."""
        w = self.judge.wrongs[sol]
        sig = code_signals.recursion(open(w.src, encoding="utf-8", errors="replace").read(), w.lang)
        if not sig.found or not self.llm:
            return False
        seconds = seconds or self.cfg.targeted_seconds * 3
        self.log.event("role", task=self.h.task.id, sol=sol, role="recursion", signal=sig.describe())
        facts = self.h.facts(sol)
        prompt = self.RECURSION_PROMPT.format(ctx=self._ctx(sol), signal=sig.describe(),
                                              facts=f"Facts so far:\n{facts}\n" if facts else "")
        progs = self._shape_programs(sol, prompt, "recursion")
        best = 0.0
        for prog, params in progs:
            if sol not in self.h.alive:
                break
            best = max(best, self._param_search(sol, prog, params, seconds / max(1, len(progs))))
        if sol in self.h.alive and progs:
            self.h.add_fact(sol, f"recursion-shaped inputs ({len(progs)} shapes) reached {best:.2f}s, "
                                 f"threshold {self.judge.tle_limit:.2f}s")
        return sol not in self.h.alive

    def _shape_programs(self, sol, prompt, tag, shapes=2):
        """Ask for knob generators (the WORST interface: PARAMS + gen) and keep the ones that pass the self-check."""
        prompt += (f"\nGive {shapes} DIFFERENT shapes, each as its own complete ```python block. "
                   f"Knob ranges must be real ranges (low < high).")
        msgs = [{"role": "system", "content": SYS}, {"role": "user", "content": prompt}]
        text = self.llm.chat(msgs, temperature=0.6, sample=0, max_tokens=12000, tag=f"{self.h.key(sol)}:{tag}")
        codes = re.findall(r"```(?:python|py)\s*\n(.*?)```", text, flags=re.S)
        progs = []
        for i, code in enumerate(codes[:shapes]):
            if "PARAMS" in code and "def gen" in code:
                got = self._worst_program(sol, f"{tag}{i}", code, msgs)
                if got:
                    progs.append(got)
        return progs

    # ------------------------------------------------------------------ tle
    def corpus(self, sol, seconds=None):
        """CPU only: mutate the shared corpus (inputs that broke sibling solutions, slow inputs, inputs proposed
        by other roles). Inputs that break one solution are often near the bug of another."""
        if not self.h.corpus:
            return False
        self.h.stress_raw(seconds or self.cfg.raw_seconds, strategy="corpus", corpus_only=True)
        return sol not in self.h.alive

    def _coverage_seeds(self):
        seeds = list(self.prep.sample_inputs()) + list(self.h.corpus)
        if self.h.gen is not None:
            for s in range(16):
                g = run(
                    self.h.gen,
                    b"",
                    tl=10,
                    ml_mb=2048,
                    args=(str(700000 + s + 1000 * self.cfg.seed), ("tiny", "small", "edge")[s % 3]),
                )
                if g.ok and g.out.strip():
                    seeds.append(g.out)
        return [s for s in seeds if s.strip() and len(s) < 20000]

    def cov(self, sol, seconds=None):
        """CPU only, AFL-style: mutate inputs, keep those that reach NEW coverage features (edge x hit-count bucket)
        of THIS wrong solution, check every valid mutant as a hack. Compensates generators that never produce
        the structure that drives the code into its buggy branch."""
        from . import coverage as C

        if self.judge.validator is None:
            return False
        cp = C.instrument(self.judge.wrongs[sol], os.path.join(self.prep.build, "cov"))
        if cp is None:
            return False
        seconds = seconds or self.cfg.raw_seconds
        seeds = self._coverage_seeds()
        if not seeds:
            return False
        vocab = sorted(
            {int(m.group()) + d for s in seeds for m in NUM.finditer(s) for d in (-1, 0, 1)} | set(range(0, 7))
        )[:3000]
        tl_cov, ml = max(self.judge.tl * 5, 5), self.judge.ml
        seen, queue, lock = set(), [], threading.Lock()
        for s in seeds:
            f, _ = C.features(cp, s, tl_cov, ml)
            if f - seen:
                seen |= f
                queue.append(s)
        stats = {"execs": 0, "invalid": 0, "new_cov": 0}
        counter = [0]
        deadline = time.time() + seconds

        def job(_):
            with lock:
                counter[0] += 1
                rnd = random.Random(
                    (counter[0] * 7919 + int(sol) if str(sol).isdigit() else counter[0]) + 10**9 * self.cfg.seed
                )
                base = rnd.choice(queue[-30:]) if rnd.random() < 0.7 else rnd.choice(queue)
            inp = C.mutate(base, rnd, vocab)
            if not inp or not inp.strip():
                return
            if not inp.endswith(b"\n"):
                inp += b"\n"
            stats["execs"] += 1
            if not self.judge.validate(inp)[0]:
                stats["invalid"] += 1
                return
            a, _ = self.judge.author_ok(inp)
            if a is None:
                stats["invalid"] += 1
                return
            v, _ = self.judge.verdict(sol, inp, a)
            if v:
                cv, info = self.judge.confirm(sol, inp)
                if cv:
                    self.h.record(sol, inp, cv, "cov", info)
                    return
            f, _ = C.features(cp, inp, tl_cov, ml)
            with lock:
                new = f - seen
                if new:
                    seen.update(new)
                    queue.append(inp)
                    stats["new_cov"] += 1
            if new:
                self.h.add_corpus(inp)

        with ThreadPoolExecutor(self.cfg.workers) as ex:
            while time.time() < deadline and sol in self.h.alive:
                list(ex.map(job, range(self.cfg.workers * 2)))
        self.log.event(
            "role",
            task=self.h.task.id,
            sol=sol,
            role="cov",
            features=len(seen),
            queue=len(queue),
            hacked=sol not in self.h.alive,
            **stats,
        )
        if sol in self.h.alive:
            self.h.add_fact(
                sol,
                f"coverage-guided fuzzing: {stats['execs']} mutants reaching {len(seen)} coverage "
                f"features of the wrong solution did not break it",
            )
        return sol not in self.h.alive

    SMUT_PROMPT = """{ctx}
Write a STRUCTURE-PRESERVING MUTATOR for inputs of this problem, used for coverage-guided fuzzing of the wrong
solution above. Blind token mutations fail here: most mutants violate the constraints and are rejected.

def mutate(inp: str, rnd) -> str:
    # rnd is random.Random. Return a NEW input that is STILL VALID (every constraint and guarantee of the statement),
    # obtained from `inp` by 1-3 small structural edits, e.g.: change one value (inside its range), set a value to
    # an extreme (min/max/0/1/equal to a neighbour), insert or delete an element/edge/query AND update the counts,
    # swap/reverse/sort a segment, duplicate a part, merge test cases. Prefer edits that move the input towards the
    # suspicious cases of THIS wrong solution (see its code). Never return the input unchanged.

Valid example inputs:
{examples}
{feedback}Give only the code in one ```python block (stdlib only, no top-level side effects)."""

    SMUT_HARNESS = """import sys, random
{code}
inp = sys.stdin.read()
seed, k = int(sys.argv[1]), int(sys.argv[2])
out = []
for i in range(k):
    rnd = random.Random(seed * 1000 + i)
    try:
        m = mutate(inp, rnd)
        if isinstance(m, str) and m.strip():
            out.append(m.strip() + "\\n")
    except Exception as e:
        print("ERR", repr(e)[:200], file=sys.stderr)
sys.stdout.write("\\n=====MUT=====\\n".join(out))
"""

    def _smut_program(self, sol, seeds, attempts=3):
        """Qwen writes mutate(); keep it only if most mutants pass the validator (repair with feedback)."""
        ex = "\n".join(f"```\n{_short(s, 1500)}\n```" for s in seeds[:3])
        feedback = ""
        for attempt in range(attempts):
            text = self.llm.chat(
                [
                    {"role": "system", "content": SYS},
                    {
                        "role": "user",
                        "content": self.SMUT_PROMPT.format(ctx=self._ctx(sol), examples=ex, feedback=feedback),
                    },
                ],
                temperature=0.4 + 0.2 * attempt,
                sample=attempt,
                max_tokens=4000,
                tag=f"{self.h.key(sol)}:smut",
            )
            lang, code = extract_code(text, prefer=("python", "py"))
            if not code or "def mutate" not in code:
                feedback = "\nYour answer had no `def mutate(inp, rnd)` in a python block.\n"
                continue
            prog = compile_program(
                self._write(f"smut_{sol}_{attempt}.py", self.SMUT_HARNESS.format(code=code)),
                os.path.join(self.prep.build, "smut"),
                f"smut{sol}",
            )
            ok = tot = 0
            bad = []
            for i, s in enumerate(seeds[:4]):
                r = run(prog, s, tl=20, ml_mb=2048, args=(str(i), "8"))
                muts = [m.encode() for m in r.out.decode(errors="replace").split("\n=====MUT=====\n") if m.strip()]
                if not muts:
                    bad.append(f"no mutants for an input; stderr: {_short(r.err, 200)}")
                for m in muts:
                    tot += 1
                    v, why = self.judge.validate(m)
                    if v:
                        ok += 1
                    elif len(bad) < 4:
                        bad.append(f"INVALID mutant ({_short(why, 150)}): {_short(m, 200)!r}")
            rate = ok / max(tot, 1)
            self.log.event("smut_prep", task=self.h.task.id, sol=sol, attempt=attempt, valid_rate=round(rate, 2), n=tot)
            if rate >= 0.5:
                return prog, rate
            feedback = (
                f"\nYour previous mutator produced only {ok}/{tot} valid inputs:\n"
                + "\n".join(bad)
                + "\nFix it: every mutant must satisfy ALL constraints.\n"
            )
        return None, 0.0

    def smut(self, sol, seconds=None):
        """H1: coverage-guided fuzzing with a Qwen-written structure-preserving mutator."""
        from . import coverage as C

        if self.judge.validator is None or self.llm is None:
            return False
        # HB_SMUT_COV=0: structural mutations WITHOUT coverage selection (ablation H1a)
        cp = (
            None
            if not setting("HB_SMUT_COV")
            else C.instrument(self.judge.wrongs[sol], os.path.join(self.prep.build, "cov"))
        )
        seeds = list(self.prep.sample_inputs()) + [c for c in self.h.corpus if len(c) < 20000]
        if self.h.gen is not None:
            for s in range(12):
                g = run(self.h.gen, b"", tl=10, ml_mb=2048, args=(str(800000 + s), ("tiny", "small", "edge")[s % 3]))
                if g.ok and g.out.strip() and len(g.out) < 20000:
                    seeds.append(g.out)
        seeds = [s for s in seeds if s.strip() and self.judge.validate(s)[0]]
        if not seeds:
            return False
        prog, rate = self._smut_program(sol, seeds)
        if prog is None:
            return False
        seconds = seconds or setting("HB_SMUT_SECONDS", default=self.cfg.raw_seconds * 2)
        tl_cov, ml = max(self.judge.tl * 5, 5), self.judge.ml
        seen, queue, lock = set(), [], threading.Lock()
        for s in seeds:
            f, _ = C.features(cp, s, tl_cov, ml) if cp else (set(), None)
            if f - seen or not cp:
                seen |= f
                queue.append(s)
        stats = {"execs": 0, "invalid": 0, "new_cov": 0}
        counter = [0]
        deadline = time.time() + seconds

        def job(_):
            with lock:
                counter[0] += 1
                c = counter[0]
                base = random.Random(c).choice(queue[-40:] if random.Random(c).random() < 0.7 else queue)
            r = run(prog, base, tl=20, ml_mb=2048, args=(str(c), "4"))
            for m in r.out.decode(errors="replace").split("\n=====MUT=====\n"):
                if sol not in self.h.alive or not m.strip():
                    continue
                inp = m.strip().encode() + b"\n"
                stats["execs"] += 1
                if not self.judge.validate(inp)[0]:
                    stats["invalid"] += 1
                    continue
                a, _ = self.judge.author_ok(inp)
                if a is None:
                    stats["invalid"] += 1
                    continue
                v, _ = self.judge.verdict(sol, inp, a)
                if v:
                    cv, info = self.judge.confirm(sol, inp)
                    if cv:
                        self.h.record(sol, inp, cv, "smut", info)
                        return
                f, _ = C.features(cp, inp, tl_cov, ml) if cp else ({hash(inp)}, None)
                with lock:
                    new = f - seen
                    if new:
                        seen.update(new)
                        queue.append(inp)
                        stats["new_cov"] += 1

        with ThreadPoolExecutor(self.cfg.workers) as ex:
            while time.time() < deadline and sol in self.h.alive:
                list(ex.map(job, range(self.cfg.workers * 2)))
        self.log.event(
            "role",
            task=self.h.task.id,
            sol=sol,
            role="smut",
            valid_rate=round(rate, 2),
            queue=len(queue),
            hacked=sol not in self.h.alive,
            **stats,
        )
        return sol not in self.h.alive

    # ------------------------------------------------------------------ agent (H3: function calling)
    AGENT_TOOLS = [
        {
            "type": "function",
            "function": {
                "name": "run_input",
                "description": "Run ONE complete test input: validator verdict, author answer, wrong answer, first differing token, times. "
                "If the input breaks the wrong solution, the hunt ends.",
                "parameters": {"type": "object", "properties": {"input": {"type": "string"}}, "required": ["input"]},
            },
        },
        {
            "type": "function",
            "function": {
                "name": "run_generator",
                "description": "Python code defining gen(seed: int) -> str (one complete VALID input; use random.Random(seed)). "
                "It is run for `count` seeds, every input is validated and checked against both solutions.",
                "parameters": {
                    "type": "object",
                    "properties": {"code": {"type": "string"}, "count": {"type": "integer"}},
                    "required": ["code"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "trace",
                "description": "Values of variables each time a line of the WRONG solution is reached (before it executes), on an input. "
                "Python solutions only.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "line": {"type": "integer"},
                        "variables": {"type": "array", "items": {"type": "string"}},
                        "input": {"type": "string"},
                    },
                    "required": ["line", "variables", "input"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "coverage",
                "description": "How many coverage features (edges x hit-count) of the WRONG solution an input reaches, and how many of "
                "them no previous input in this session reached. Use it to see whether an input explores new code.",
                "parameters": {"type": "object", "properties": {"input": {"type": "string"}}, "required": ["input"]},
            },
        },
        {
            "type": "function",
            "function": {
                "name": "fuzz",
                "description": "Blind token-level mutation fuzzing starting from an input, for up to 60 seconds; reports how many valid "
                "mutants were tried and whether one broke the wrong solution.",
                "parameters": {
                    "type": "object",
                    "properties": {"input": {"type": "string"}, "seconds": {"type": "integer"}},
                    "required": ["input"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "smart_fuzz",
                "description": "Coverage-guided fuzzing with a structure-preserving mutator written for this problem (expensive, ~2-4 "
                "minutes). Use when the bug needs a rare structure you cannot construct by hand.",
                "parameters": {"type": "object", "properties": {}},
            },
        },
    ]
    AGENT_PROMPT = """{ctx}
You are investigating why this wrong solution fails, with tools. Plan: read the wrong code and the correct one,
form a hypothesis about the bug and the input property that triggers it, then TEST it with the tools (run_input for
hand-made inputs, run_generator for families of inputs, trace/coverage to see what the code actually does).
Revise the hypothesis from the facts. Never guess outputs by hand: the tools run both programs. Keep inputs valid."""

    def _agent_tools(self, sol, cp, used_tools):
        from . import coverage as C

        seen = set()

        def tool(name, args):
            if name == "run_input":
                inp = str(args.get("input", "")).strip().encode() + b"\n"
                if self.h.try_input(inp, "agent", [sol]):
                    return "BROKEN: this input breaks the wrong solution."
                return self.describe_run(sol, inp)[0]
            if name == "run_generator":
                code, count = str(args.get("code", "")), max(1, min(int(args.get("count", 30) or 30), 200))
                if "def gen" not in code:
                    return "error: the code must define gen(seed: int) -> str"
                prog = compile_program(
                    self._write(f"agent_gen_{sol}.py", HARNESS_GEN.format(code=code)),
                    os.path.join(self.prep.build, "agent"),
                    f"agentgen{sol}",
                )
                valid = invalid = errors = 0
                why = ""
                for s in range(count):
                    g = run(prog, b"", tl=10, ml_mb=2048, args=(str(s),))
                    if not g.ok or not g.out.strip():
                        errors += 1
                        why = why or _short(g.err, 200)
                        continue
                    ok, w = self.judge.validate(g.out)
                    if not ok:
                        invalid += 1
                        why = why or "invalid: " + _short(w, 200)
                        continue
                    valid += 1
                    if self.h.try_input(g.out, "agent_gen", [sol]):
                        return f"BROKEN on seed {s}."
                return (
                    f"{count} seeds: {valid} valid inputs tried, none broke it; {invalid} invalid, {errors} "
                    f"generator errors. {why}"
                )
            if name == "trace":
                if self.judge.wrongs[sol].lang != "py":
                    return "trace is available for Python solutions only"
                inp = str(args.get("input", "")).strip().encode() + b"\n"
                return trace_values(
                    self.judge.wrongs[sol].src,
                    int(args.get("line", 1)),
                    [str(v) for v in args.get("variables", [])][:4],
                    inp,
                )[:1500]
            if name == "coverage":
                if cp is None:
                    return "coverage unavailable"
                inp = str(args.get("input", "")).strip().encode() + b"\n"
                f, _ = C.features(cp, inp, max(self.judge.tl * 5, 5), self.judge.ml)
                new = len(f - seen)
                seen.update(f)
                return f"{len(f)} features, {new} new compared to previous inputs of this session"
            if name == "fuzz":
                inp = str(args.get("input", "")).strip().encode() + b"\n"
                secs = max(5, min(int(args.get("seconds", 30) or 30), 60))
                rnd = random.Random(len(used_tools))
                vocab = sorted({int(m.group()) + d for m in NUM.finditer(inp) for d in (-1, 0, 1)} | set(range(7)))
                end, tried = time.time() + secs, 0
                while time.time() < end and sol in self.h.alive:
                    m = C.mutate(inp, rnd, vocab)
                    if m and self.judge.validate(m)[0]:
                        tried += 1
                        if self.h.try_input(m if m.endswith(b"\n") else m + b"\n", "agent_fuzz", [sol]):
                            return f"BROKEN after {tried} valid mutants."
                return f"{tried} valid mutants in {secs}s, none broke it"
            if name == "smart_fuzz":
                return "BROKEN" if self.smut(sol) else "smart fuzzing did not break it"
            return f"unknown tool {name}"

        return tool

    def agent(self, sol, steps=None):
        """H3: the model chooses tools itself; ends when the solution is broken, the step limit or the token budget."""
        if self.llm is None or not hasattr(self.llm, "chat_tools"):
            return False
        from . import coverage as C

        steps = steps or setting("HB_AGENT_STEPS")
        key = self.h.key(sol)
        cp = C.instrument(self.judge.wrongs[sol], os.path.join(self.prep.build, "cov"))
        msgs = [
            {"role": "system", "content": SYS},
            {"role": "user", "content": self.AGENT_PROMPT.format(ctx=self._ctx(sol, with_author=True))},
        ]
        used_tools = []

        tool = self._agent_tools(sol, cp, used_tools)
        for step in range(steps):
            if sol not in self.h.alive:
                break
            if self.llm.used(key) >= self.cfg.sol_tokens:
                break
            try:
                msg = self.llm.chat_tools(msgs, self.AGENT_TOOLS, tag=f"{key}:agent")
            except RuntimeError as e:
                self.log.event("role", task=self.h.task.id, sol=sol, role="agent", error=str(e)[:200])
                return False
            calls = msg.get("tool_calls") or []
            if not calls and step <= 1 and not any(m.get("tool_calls") for m in msgs if m.get("role") == "assistant"):
                silent = getattr(self, "_agent_silent", 0) + 1
                self._agent_silent = silent
                if silent >= 2:  # endpoint ignores `tools`: do not burn the budget
                    self.log.event(
                        "role", task=self.h.task.id, sol=sol, role="agent", error="no tool calls: tools unsupported?"
                    )
                    return False
            msgs.append(
                {"role": "assistant", "content": msg.get("content") or "", **({"tool_calls": calls} if calls else {})}
            )
            if not calls:
                for raw in _INPUT_RE.findall(msg.get("content") or "")[:3]:
                    if raw.strip() and self.h.try_input(raw.strip().encode() + b"\n", "agent", [sol]):
                        break
                msgs.append(
                    {"role": "user", "content": "Use the tools to test your hypothesis (run_input / run_generator)."}
                )
                continue
            for c in calls[:3]:
                fn = c.get("function", {})
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except Exception:
                    args = {}
                try:
                    out = tool(fn.get("name", ""), args if isinstance(args, dict) else {})
                except Exception as e:
                    out = f"tool error: {e!r}"[:300]
                used_tools.append(fn.get("name", ""))
                msgs.append({"role": "tool", "tool_call_id": c.get("id", ""), "content": str(out)[:2000]})
        self.log.event(
            "role",
            task=self.h.task.id,
            sol=sol,
            role="agent",
            steps=step + 1,
            tools=used_tools,
            hacked=sol not in self.h.alive,
        )
        return sol not in self.h.alive

    # ------------------------------------------------------------------ static (H4: static analysis)
    def static_findings(self, sol):
        """Deterministic static comparison of the wrong solution with the author's (no model)."""
        import difflib

        wsrc = open(self.judge.wrongs[sol].src, encoding="utf-8", errors="replace").read()
        asrc = open(self.h.task.correct, encoding="utf-8", errors="replace").read()
        lits = lambda s: set(re.findall(r"(?<![\w.])\d+(?:e\d+)?(?![\w.])", s))
        nums = lambda s: {int(float(x)) for x in lits(s) if len(x) < 19}
        f = []
        extra = sorted(nums(wsrc) - nums(asrc), key=lambda x: -abs(x))[:8]
        thr = sorted(_thresholds(wsrc, self.judge.wrongs[sol].lang) - nums(asrc), key=lambda x: -abs(x))[:8]
        if thr:
            f.append(
                "thresholds the wrong solution compares against (bounds, loop limits): " + ", ".join(map(str, thr))
            )
            extra = sorted(set(extra) | set(thr), key=lambda x: -abs(x))[:12]
        if extra:
            f.append(
                "constants used only by the wrong solution (array sizes, thresholds, moduli): "
                + ", ".join(map(str, extra))
            )
        if self.judge.wrongs[sol].lang == "cpp":
            ll_w, ll_a = len(re.findall(r"long\s+long|int64_t|__int128", wsrc)), len(
                re.findall(r"long\s+long|int64_t|__int128", asrc)
            )
            if ll_a and not ll_w:
                f.append("the author uses 64-bit integers, the wrong solution uses none: look for int overflow")
            if re.search(r"\b(float|double)\b", wsrc) and not re.search(r"\b(float|double)\b", asrc):
                f.append("the wrong solution uses floating point where the author does not: precision errors")
        if re.search(r"\brecursion|def \w+\(.*\):[\s\S]*\breturn \w+\(", wsrc) and self.judge.wrongs[sol].lang == "py":
            f.append("recursive Python: deep recursion may crash (RecursionError / stack)")
        sm = difflib.SequenceMatcher(
            None,
            [l.strip() for l in asrc.splitlines() if l.strip()],
            [l.strip() for l in wsrc.splitlines() if l.strip()],
        )
        if sm.ratio() > 0.5:  # similar code: report the differing lines (operators, +-1, bounds)
            al = [l.strip() for l in asrc.splitlines() if l.strip()]
            wl = [l.strip() for l in wsrc.splitlines() if l.strip()]
            for tag, i1, i2, j1, j2 in sm.get_opcodes():
                if tag != "equal" and len(f) < 14:
                    f.append(f"author `{' | '.join(al[i1:i2])[:120]}` vs wrong `{' | '.join(wl[j1:j2])[:120]}`")
        return f, extra

    def static(self, sol):
        """H4: static findings -> (1) code constants +-1 into a format-level fuzzer (CPU), (2) a probe that sees them."""
        findings, extra = self.static_findings(sol)
        self.log.event("static", task=self.h.task.id, sol=sol, findings=findings[:10])
        if extra:
            seeds_vocab = {v + d for v in extra for d in (-1, 0, 1)}
            self.h.extra_vocab = getattr(self.h, "extra_vocab", set()) | seeds_vocab
            self.h.stress_raw(self.cfg.raw_seconds or 40, strategy="static_fuzz")
            if sol not in self.h.alive:
                return True
        if findings:
            self.h.add_fact(sol, "Static analysis of the wrong solution vs the author's:\n  " + "\n  ".join(findings))
        return self.probe(sol, steps=3, tag_round=7) if self.llm else False

    def tle(self, sol, seconds=None):
        """Maximise wrong CPU time: start from the slowest generator tests, then mutate tokens."""
        seconds = seconds or self.cfg.targeted_seconds * 2
        gen = self.h.gen
        if gen is None:
            return False
        rnd = random.Random(11)
        # control input (idea from the fib93 study in master): slow already on the smallest valid sample ->
        # the slowness does not depend on the input, climbing is pointless; any valid input is the candidate
        ctrl = [x for x in self.prep.sample_inputs() if x.strip() and self.judge.validate(x)[0]]
        if ctrl:
            c = min(ctrl, key=len)
            if self.judge.author_ok(c)[0] is not None:
                t_ctrl = sorted(self.judge.run_wrong(sol, c).time for _ in range(3))[1]
                if t_ctrl >= 0.5 * self.judge.tle_limit:
                    self.h.try_input(c, "tle_control", [sol])
                    if sol in self.h.alive:
                        self.h.offer_candidate(sol, c, t_ctrl, "tle_input_independent")
                        self.h.add_fact(
                            sol,
                            f"the wrong solution needs {t_ctrl:.2f}s even on the smallest sample: its "
                            f"time does not depend on the input (precomputation)",
                        )
                    self.log.event(
                        "role",
                        task=self.h.task.id,
                        sol=sol,
                        role="tle",
                        control_time=round(t_ctrl, 3),
                        input_independent=True,
                        hacked=sol not in self.h.alive,
                    )
                    return sol not in self.h.alive
        deadline = time.time() + seconds
        pool = []  # (time, inp)

        def measure(inp):
            if not inp.strip() or not self.judge.validate(inp)[0]:
                return None
            a, _ = self.judge.author_ok(inp)
            if a is None:
                return None
            w = self.judge.run_wrong(sol, inp)
            return w.time, inp, w.status

        def job(s):
            if pool and s % 3:
                inp = mutate(rnd.choice(pool[:5])[1], rnd, big=True)
            else:
                g = run(gen, b"", tl=10, ml_mb=2048, args=(str(s), ("max", "edge")[s % 2]))
                inp = g.out if g.ok else b""
            return measure(inp)

        seed = 2 * 10**6
        with ThreadPoolExecutor(max(2, self.cfg.workers // 2)) as ex:
            while time.time() < deadline and sol in self.h.alive:
                for r in ex.map(job, range(seed, seed + self.cfg.workers)):
                    if r is None:
                        continue
                    t, inp, st = r
                    if st != "OK":
                        self.h.try_input(inp, "tle_climb", [sol])
                    pool.append((t, inp))
                seed += self.cfg.workers
                pool.sort(key=lambda x: -x[0])
                del pool[20:]
        best = pool[0][0] if pool else 0
        if pool and sol in self.h.alive:
            # median of 3 runs: one noisy run must not decide the ranking of TLE candidates
            best = sorted([best] + [self.judge.run_wrong(sol, pool[0][1]).time for _ in range(2)])[1]
            self.h.offer_candidate(sol, pool[0][1], best, "tle_climb")
        self.log.event(
            "role",
            task=self.h.task.id,
            sol=sol,
            role="tle",
            best_time=round(best, 3),
            threshold=self.judge.tle_limit,
            hacked=sol not in self.h.alive,
        )
        if sol in self.h.alive and pool:
            self.h.add_fact(
                sol,
                f"TLE search: slowest valid input found makes the wrong solution run {best:.2f}s "
                f"(threshold {self.judge.tle_limit:.1f}s)",
            )
        return sol not in self.h.alive


def _thresholds(src, lang):
    """Integer constants used in comparisons / loop bounds of a program (Python: ast, C++: regex)."""
    out = set()
    if lang == "py":
        try:
            tree = __import__("ast").parse(src)
        except SyntaxError:
            tree = None
        if tree is not None:
            A = __import__("ast")
            for node in A.walk(tree):
                if isinstance(node, A.Compare):
                    for c in [node.left] + list(node.comparators):
                        if isinstance(c, A.Constant) and isinstance(c.value, int) and not isinstance(c.value, bool):
                            out.add(c.value)
                elif isinstance(node, A.Call) and getattr(node.func, "id", "") == "range":
                    for c in node.args:
                        if isinstance(c, A.Constant) and isinstance(c.value, int):
                            out.add(c.value)
    else:
        for m in re.finditer(
            r"(?:<=|>=|<|>|==|!=)\s*\(?\s*(-?\d+)(?:LL|ll|L|l|u|U)?\b|\b(\d+)(?:LL|ll)?\s*(?:<=|>=|<|>|==|!=)", src
        ):
            v = m.group(1) or m.group(2)
            if v and len(v) < 19:
                out.add(int(v))
    return {v for v in out if abs(v) >= 2}
