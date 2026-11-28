"""Stress testing: gen -> validate -> reference -> all open solutions -> judge.

A failure is recorded per solution with a verdict (WA/RE/TL/ML) and a
reliability flag:
    reliable  - reproduced on a sequential re-run (and with -O0 for C++)
    doubtful  - TL below 3x the limit, or only reproduced at -O2, etc.
A doubtful hack keeps the solution open so that search continues for a reliable one.
"""
from __future__ import annotations

import hashlib
import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .problem import Problem
from .runner import Program, RunResult
from .tools import Tools, work_dir

TL_FACTOR = 3.0  # a TL counts only when CPU time is at least this many limits


@dataclass
class Hack:
    sid: str
    verdict: str          # WA | RE | TL | ML
    reliable: bool
    method: str           # e.g. manual:small, llm:edge, targeted
    detail: str
    test_size: int
    found_after_tests: int
    found_after_s: float


@dataclass
class StressStats:
    tests: int = 0
    gen_fail: int = 0
    invalid: int = 0
    duplicate: int = 0
    ref_fail: int = 0
    seconds: float = 0.0
    invalid_examples: list[str] = field(default_factory=list)


def run_timeout(p: Problem) -> float:
    return p.time_limit * TL_FACTOR + 1.0


def classify(p: Problem, tools: Tools, test: bytes, res: RunResult, ref_out: bytes) -> tuple[str | None, str]:
    """Return (verdict or None if accepted, detail)."""
    lim = p.time_limit
    if res.status == "TL":
        return "TL", f"killed after {res.wall:.1f}s wall"
    if res.cpu is not None and res.cpu > lim:
        return "TL", f"cpu {res.cpu:.2f}s > {lim}s"
    if res.mem_mb is not None and res.mem_mb > p.memory_mb:
        return "ML", f"peak {res.mem_mb:.0f}MB > {p.memory_mb}MB"
    if res.status in ("RE", "OL", "CE", "SE"):
        tail = res.stderr.decode(errors="replace").strip().splitlines()[-1:] or [""]
        return "RE", f"{res.status} rc={res.returncode} {tail[0][:200]}"
    ok, why = tools.judge(test, res.stdout, ref_out)
    if ok:
        return None, ""
    return "WA", why


def confirm(p: Problem, tools: Tools, prog: Program, test: bytes, ref_out: bytes, verdict: str) -> tuple[bool, str]:
    """Re-run alone; for C++ also at -O0. Reliable only if every run fails."""
    notes = []
    opts = ["-O2", "-O0"] if prog.lang == "cpp" else ["-O2"]
    for opt in opts:
        res = prog.run(test, timeout=max(run_timeout(p), p.time_limit * 6), opt=opt)
        v, d = classify(p, tools, test, res, ref_out)
        if v is None:
            return False, f"passes on re-run {opt}"
        if v == "TL":
            cpu = res.cpu if res.cpu is not None else res.wall
            if res.status != "TL" and cpu < p.time_limit * TL_FACTOR:
                return False, f"TL only {cpu:.2f}s cpu (<{TL_FACTOR}x limit)"
        notes.append(f"{opt}:{v}")
    return True, " ".join(notes)


class Session:
    """Holds the state of one problem: open solutions and found hacks."""

    def __init__(self, p: Problem, tools: Tools | None, log=print):
        self.p = p
        self.tools = tools
        self.log = log
        self.dir = work_dir(p.tid)
        self.hack_dir = self.dir / "hacks"
        self.hack_dir.mkdir(exist_ok=True)
        self.hacks: dict[str, Hack] = {}
        self.seen: set[str] = set()
        self.tests_total = 0
        self.slowest: dict[str, float] = {}   # sid -> max CPU seen on any test
        self.t0 = time.time()
        self._load_existing()
        self._precompile()

    def _precompile(self):
        """Build every C++ program (-O2 and -O0) in parallel up front."""
        progs = [self.p.reference, *self.p.solutions.values()]
        jobs = [(pr, opt) for pr in progs if pr.lang == "cpp" for opt in ("-O2", "-O0")]
        if not jobs:
            return
        def build(job):
            try:
                job[0].command(job[1])
            except Exception as e:  # reported later as CE when the program is run
                self.log(f"  ! compile {job[0].path.name} {job[1]}: {str(e)[:200]}")
        with ThreadPoolExecutor(max_workers=8) as ex:
            list(ex.map(build, jobs))

    # ---- persistence -----------------------------------------------------
    def _load_existing(self):
        meta = self.dir / "hacks.json"
        if meta.exists():
            for sid, h in json.loads(meta.read_text(encoding="utf-8")).items():
                if (self.hack_dir / self.p.hack_name(sid)).exists():
                    self.hacks[sid] = Hack(**h)

    def _save(self):
        (self.dir / "hacks.json").write_text(
            json.dumps({k: asdict(v) for k, v in self.hacks.items()}, ensure_ascii=False, indent=1),
            encoding="utf-8")

    def open_solutions(self) -> list[str]:
        return [s for s in self.p.solutions if not (s in self.hacks and self.hacks[s].reliable)]

    # ---- one test --------------------------------------------------------
    def try_test(self, test: bytes, method: str, stats: StressStats,
                 targets: list[str] | None = None, validated: bool = False) -> list[str]:
        """Run one candidate test on all open solutions. Returns ids newly hacked (reliably)."""
        h = hashlib.sha256(test).hexdigest()
        if h in self.seen:
            stats.duplicate += 1
            return []
        self.seen.add(h)
        if self.p.input_limit and len(test) > self.p.input_limit:
            stats.invalid += 1
            if len(stats.invalid_examples) < 5:
                stats.invalid_examples.append(f"input is {len(test)} bytes > statement limit {self.p.input_limit}")
            return []
        if not validated:
            ok, why = self.tools.is_valid(test)
            if not ok:
                stats.invalid += 1
                if len(stats.invalid_examples) < 5:
                    stats.invalid_examples.append(why)
                return []
        stats.tests += 1
        self.tests_total += 1
        ref = self.p.reference.run(test, timeout=run_timeout(self.p))
        if ref.status != "OK" or (ref.cpu is not None and ref.cpu > self.p.time_limit * TL_FACTOR):
            stats.ref_fail += 1
            return []
        ok, why = self.tools.judge(test, ref.stdout, ref.stdout)
        if not ok:  # checker rejects the reference itself: checker or test is broken
            stats.ref_fail += 1
            self.log(f"  ! checker rejects reference output: {why}")
            return []
        sids = [s for s in (targets or self.open_solutions()) if s in self.open_solutions()]
        with ThreadPoolExecutor(max_workers=max(1, len(sids))) as ex:
            results = dict(zip(sids, ex.map(
                lambda s: self.p.solutions[s].run(test, timeout=run_timeout(self.p)), sids)))
        for sid, res in results.items():
            cpu = res.cpu if res.cpu is not None else res.wall
            if res.status == "TL":
                cpu = max(cpu, run_timeout(self.p))
            if cpu > self.slowest.get(sid, 0.0):
                self.slowest[sid] = cpu
        new = []
        for sid, res in results.items():
            verdict, detail = classify(self.p, self.tools, test, res, ref.stdout)
            if verdict is None:
                continue
            reliable, note = confirm(self.p, self.tools, self.p.solutions[sid], test, ref.stdout, verdict)
            prev = self.hacks.get(sid)
            if prev and (prev.reliable or not reliable):
                continue  # keep the earlier (or the better) hack
            self.hacks[sid] = Hack(sid, verdict, reliable, method, f"{detail}; {note}", len(test),
                                   self.tests_total, round(time.time() - self.t0, 1))
            (self.hack_dir / self.p.hack_name(sid)).write_bytes(test)
            flag = "" if reliable else " (doubtful)"
            self.log(f"  + {self.p.tid}-{sid}: {verdict}{flag} by {method}, {len(test)} bytes, {detail[:80]}")
            if reliable:
                new.append(sid)
        if new or results:
            self._save()
        return new

    # ---- the stress loop -------------------------------------------------
    def stress(self, budget_s: float = 120.0, max_tests: int = 2000, max_big: int = 6,
               label: str | None = None, perf_budget_s: float = 240.0) -> StressStats:
        stats = StressStats()
        if self.tools is None:
            return stats
        label = label or self.tools.source
        start = time.time()
        seed = 0
        # phase 1: small and edge tests, mostly small
        pattern = [m for m in ["small"] * 7 + ["edge"] * 3 if m not in self.tools.disabled]
        while pattern and self.open_solutions() and stats.tests < max_tests and time.time() - start < budget_s:
            mode = pattern[seed % len(pattern)]
            seed += 1
            test, err = self.tools.generate(seed, mode)
            if test is None:
                stats.gen_fail += 1
                if stats.gen_fail > 20 and stats.gen_fail > stats.tests:
                    self.log(f"  ! generator keeps failing: {err}")
                    break
                continue
            self.try_test(test, f"{label}:{mode}", stats)
            if stats.invalid > 30 and stats.invalid > 2 * stats.tests:
                self.log(f"  ! generator mostly invalid, e.g. {stats.invalid_examples[:1]}")
                break
        # phase 2: max tests for whoever is still open (TL/ML). Performance-guided: while some open
        # solution gets close to the time limit, keep drawing more worst-case tests from the
        # Qwen generator (tests are only selected, never altered), within an extra time budget.
        k, limit_big, t2 = 0, max_big, time.time()
        while "max" not in self.tools.disabled and k < limit_big and self.open_solutions():
            test, err = self.tools.generate(100000 + k, "max", timeout=60)
            k += 1
            if test is None:
                stats.gen_fail += 1
                continue
            self.try_test(test, f"{label}:max", stats)
            near = [sid for sid in self.open_solutions()
                    if self.slowest.get(sid, 0.0) >= 0.5 * self.p.time_limit]
            if near and limit_big == max_big and time.time() - t2 < perf_budget_s:
                limit_big = max_big * 5
                self.log(f"  perf: {', '.join(f'{self.p.tid}-{x} {self.slowest[x]:.2f}s' for x in near)} "
                         f"near the {self.p.time_limit}s limit, drawing up to {limit_big} max tests")
            if time.time() - t2 > perf_budget_s:
                break
        stats.seconds = round(time.time() - start, 1)
        return stats
