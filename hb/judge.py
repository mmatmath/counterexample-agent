"""Local judge for one task: validator + author solution (oracle) + optional checker."""
import os
import subprocess
import tempfile

import re

from .compare import same_answer
from .execute import STRICT_ENV, run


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
        self.wa_trusted = True        # False if multiple answers and no working checker
        self.tle_limit = tl * cfg.tle_factor   # CPU seconds the wrong solution must exceed (server value if known)
        self.max_input_bytes = 15 * 2 ** 20  # judge's input file limit (server value if known)

    # ---- primitives ----
    def validate(self, inp: bytes):
        if self.validator is None:
            return True, "no validator"
        r = run(self.validator, inp, tl=10, ml_mb=2048, stack_mb=512)
        return r.ok, r.err.decode(errors="replace")[-300:]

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

    def confirm(self, sol, inp):
        """Full re-check before a test is saved: validator, author fits TL, wrong fails twice for TLE."""
        if len(inp) > self.max_input_bytes:
            return None, f"input is {len(inp)} bytes > judge limit {self.max_input_bytes}"
        ok, why = self.validate(inp)
        if not ok:
            return None, f"validator: {why}"
        a, raw = self.author_ok(inp)
        if a is None:
            return None, f"author {raw.status} {raw.time:.2f}s"
        v, w = self.verdict(sol, inp, a)
        if v is None:
            return None, "passes"
        if v == "TLE":
            v2, _ = self.verdict(sol, inp, a)
            if v2 != "TLE":
                return None, "TLE not reproducible"
        return v, f"author {a.time:.2f}s, wrong {w.status} {w.time:.2f}s"
