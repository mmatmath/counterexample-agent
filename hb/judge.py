"""Local judge for one task: validator + author solution (oracle) + optional checker."""
import os
import subprocess
import tempfile

import re

from .compare import same_answer
from .execute import STRICT_ENV, run


_INT = re.compile(r"-?\d+")
_FLOAT = re.compile(r"-?(\d+\.\d*|\.\d+)([eE][-+]?\d+)?|-?\d+[eE][-+]?\d+")


def token_shape(t):
    """Shape of an output token. Plain numbers and words are free; MIXED tokens (dates, times, 'a-b' pairs ...)
    get a compact pattern: digits -> 9, letters -> a."""
    if _INT.fullmatch(t) or _FLOAT.fullmatch(t):
        return None
    shape = re.sub(r"[A-Za-z]+", "a", re.sub(r"\d+", "9", t))
    return shape if ("9" in shape and shape != "9") else None


def output_shapes(outputs):
    return {s for o in outputs for t in o.split() for s in [token_shape(t)] if s}


class Judge:
    def __init__(self, cfg, task_id, author, wrongs, tl, ml, validator=None, checker=None):
        self.cfg = cfg
        self.task_id = task_id
        self.author = author          # Program
        self.wrongs = wrongs          # sol_no -> Program
        self.tl = tl
        self.ml = ml
        self.validator = validator    # Program or None
        self.checker = checker        # Program or None (only for multiple-answer tasks)
        self.extra_checkers = []      # independent checkers that also passed every probe (consensus)
        self.eps = 1e-6               # float tolerance (statement value if stated)
        self.sample_shapes = set()    # shapes of mixed tokens in the statement's sample outputs
        self.naive = None             # model-written brute force: vetoes inputs on which it disagrees with the author
        self.schema = None            # model-extracted declarative schema, checked deterministically (hb/schema.py)
        self.wa_trusted = True        # False if multiple answers and no working checker
        self.tle_limit = tl * cfg.tle_factor   # CPU seconds the wrong solution must exceed (server value if known)
        self.max_input_bytes = 15 * 2 ** 20  # judge's input file limit (server value if known)

    # ---- primitives ----
    def validate(self, inp: bytes):
        if self.schema is not None:
            from .schema import check
            why = check(self.schema, inp.decode(errors="replace"))
            if why:
                return False, "schema: " + why
        if self.validator is None:
            return True, "no validator"
        r = run(self.validator, inp, tl=10, ml_mb=2048, stack_mb=512)
        if not r.ok:
            return False, r.err.decode(errors="replace")[-300:]
        for i, v in enumerate(getattr(self, "extra_validators", []) or [], 2):   # consensus: all must accept
            r2 = run(v, inp, tl=10, ml_mb=2048, stack_mb=512)
            if not r2.ok:
                return False, f"validator_{i}: " + r2.err.decode(errors="replace")[-300:]
        return True, r.err.decode(errors="replace")[-300:]

    def run_author(self, inp: bytes):
        return run(self.author, inp, tl=max(self.tl * 3, 5), ml_mb=self.ml, stack_mb=self.cfg.stack_mb)

    def run_wrong(self, sol, inp: bytes):
        return run(self.wrongs[sol], inp, tl=self.tle_limit, ml_mb=self.ml, stack_mb=self.cfg.stack_mb)

    def answers_equal(self, inp, jury_out, out):
        if self.checker is None:
            return same_answer(jury_out, out, eps=self.eps)
        with tempfile.TemporaryDirectory() as d:
            paths = []
            for name, data in (("in", inp), ("out", out), ("ans", jury_out)):
                p = os.path.join(d, name)
                open(p, "wb").write(data)
                paths.append(p)
            # an answer is WRONG only if EVERY accepted checker rejects it: one over-strict checker must not
            # produce a false WA (= an invalid hack on the server); laxness is bounded by the checker probes
            for chk in [self.checker] + self.extra_checkers:
                if run(chk, b"", tl=10, ml_mb=2048, args=paths).ok:
                    return True
            return False

    def strict_env_failure(self, sol, inp):
        """Environment-sensitive check: does the wrong solution fail under CPython's default int-digit limit?
        Only meaningful for Python solutions and inputs containing a > 4300-digit number."""
        w = self.wrongs[sol]
        if w.lang != "py" or not re.search(rb"\d{4301}", inp):
            return None
        r = run(w, inp, tl=self.tle_limit, ml_mb=self.ml, stack_mb=self.cfg.stack_mb, env=STRICT_ENV)
        if r.status == "RE" and b"Exceeds the limit" in r.err:
            return "RE(strict-env int digits)"
        return None

    # ---- verdicts ----
    def author_ok(self, inp):
        """Returns (author_result or None). None = the test is too heavy / breaks the author."""
        a = self.run_author(inp)
        if not a.ok or a.time > self.tl * self.cfg.author_slack:
            return None, a
        # Output-shape sanity: on inputs that violate a guarantee ("it is guaranteed that the answer exists") the
        # author often prints GARBAGE with exit code 0 (UB). If the samples' answers contain mixed tokens such as
        # dates "13-12-2013" and the author prints a mixed token of a shape never seen there, the input is invalid.
        if self.sample_shapes:
            odd = {s for t in a.out.decode(errors="replace").split() for s in [token_shape(t)] if s} - self.sample_shapes
            if odd:
                return None, a
        # If our checker rejects the AUTHOR's own answer, the input is almost surely invalid
        # (e.g. "a valid tournament exists" guarantee violated -> hack 7-5 got INVALID_TEST on the server).
        if self.checker is not None and not self.answers_equal(inp, a.out, a.out):
            return None, a
        return a, a

    def verdict(self, sol, inp, author_res):
        """'WA' | 'RE' | 'TLE' | 'MLE' | None (passed)."""
        w = self.run_wrong(sol, inp)
        if w.status == "TLE":
            return "TLE", w
        if w.status in ("RE", "MLE"):
            return w.status, w
        if self.wa_trusted and not self.answers_equal(inp, author_res.out, w.out):
            return "WA", w
        return None, w

    def confirm(self, sol, inp, *, observations=False):
        """Full re-check before a test is saved: validator, author fits TL, wrong fails twice for TLE."""
        if len(inp) > self.max_input_bytes:
            return None, f"input is {len(inp)} bytes > judge limit {self.max_input_bytes}"
        ok, why = self.validate(inp)
        if not ok:
            return None, f"validator: {why}"
        a, raw = self.author_ok(inp)
        if a is None:
            return None, f"author {raw.status} {raw.time:.2f}s"
        # Determinism check: an input that violates a guarantee often makes the author read uninitialised memory
        # (UB) and print DIFFERENT answers on identical runs. A correct solution on a valid input is deterministic.
        a2 = self.run_author(inp)
        if not a2.ok or not same_answer(a.out, a2.out, eps=self.eps):
            return None, "author is nondeterministic on this input (guarantee violated?)"
        if self.naive is not None:
            n = run(self.naive, inp, tl=10, ml_mb=2048, stack_mb=512)
            if n.ok and not same_answer(a.out, n.out, eps=self.eps):
                return None, "independent naive solution disagrees with the author (input violates a guarantee?)"
        v, w = self.verdict(sol, inp, a)
        if v is None:
            if observations:
                return None, (f"no difference confirmed: reference {a.out[:100]!r}, candidate {w.out[:100]!r}, "
                              f"CPU {a.time:.3f}s and {w.time:.3f}s, TL {self.tl:g}s")
            return None, "passes"
        if v == "TLE":
            v2, _ = self.verdict(sol, inp, a)
            if v2 != "TLE":
                return None, "TLE not reproducible"
        return v, f"author {a.time:.2f}s, wrong {w.status} {w.time:.2f}s"
