"""Command line entry point.

    python -m agent run   [--problems DIR] [--tasks 1,4] [--tools auto|manual|llm] [--budget S]
    python -m agent pack  [--include-doubtful] [--out submissions/hacks.zip]
    python -m agent report
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

from .problem import list_problems, load_problem
from .runner import REPO
from .stress import Session
from .tools import load_tools
from . import report

DEFAULT_PROBLEMS = Path(os.environ.get("PROBLEMS_DIR", REPO.parent / "problems"))


def log(msg: str):
    print(msg, flush=True)


def cmd_run(a):
    dirs = list_problems(Path(a.problems))
    if a.tasks:
        want = set(a.tasks.split(","))
        dirs = [d for d in dirs if d.name in want]
    use_llm = a.tools in ("auto", "llm") and not a.no_llm
    if use_llm:
        from . import llm
        if not llm.available():
            log("LLM disabled: set QWEN_API_KEY (or HACK_TOKEN / TEAM_API_KEY)")
            use_llm = False
    for d in dirs:
        p = load_problem(d)
        log(f"== problem {p.tid}: {len(p.solutions)} solutions, TL {p.time_limit}s, ML {p.memory_mb}MB")
        tools = load_tools(p.tid, a.tools)
        if tools is None and use_llm and a.tools != "manual":
            from .author import author_tools
            tools = author_tools(p, log=log)
        if tools is None:
            log("  no generator/validator available, skipped")
            continue
        log(f"  tools: {tools.source} ({tools.dir})"
            f"{', checker' if tools.checker else ''}")
        if not check_samples(p, tools):
            continue
        s = Session(p, tools, log=log)
        from .stress import StressStats
        st = StressStats() if a.targeted_only else s.stress(budget_s=a.budget)
        log(f"  stress: {st.tests} tests in {st.seconds}s, invalid {st.invalid}, gen fail {st.gen_fail}, "
            f"ref fail {st.ref_fail}; open: {s.open_solutions() or '-'}")
        if s.open_solutions() and use_llm and not a.no_targeted:
            from .targeted import targeted_search
            targeted_search(s, log=log)
        report.record(p, s, st)
    report.write_csv()
    report.print_table(log)


def check_samples(p, tools) -> bool:
    """Samples from the statement must be valid and the reference must answer them."""
    good = True
    for i, (inp, out) in enumerate(p.samples, 1):
        ok, why = tools.is_valid(inp.encode())
        if not ok:
            log(f"  ! sample {i} rejected by validator: {why}")
            good = False
            continue
        r = p.reference.run(inp.encode(), timeout=p.time_limit * 3 + 1)
        ok, why = tools.judge(inp.encode(), out.encode(), r.stdout)
        if r.status != "OK" or not ok:
            log(f"  ! reference disagrees with sample {i}: {r.short()} {why}")
    if not good:
        log("  validator rejects statement samples; fix the tools first")
    return good


def cmd_estimate(a):
    import json
    from .estimate import report as est_report
    from .tools import WORK
    dirs = list_problems(Path(a.problems))
    if a.tasks:
        want = set(a.tasks.split(","))
        dirs = [d for d in dirs if d.name in want]
    open_by = None
    if a.open_only:  # targeted cost only for solutions still open in work/
        open_by = {}
        for d in dirs:
            meta = WORK / d.name / "hacks.json"
            hacks = json.loads(meta.read_text(encoding="utf-8")) if meta.exists() else {}
            p = load_problem(d)
            open_by[d.name] = [s for s in p.solutions if not hacks.get(s, {}).get("reliable")]
    est_report([load_problem(d) for d in dirs], open_by, log=log)


def cmd_ping(a):
    from . import llm
    if not llm.available():
        log("no key: set QWEN_API_KEY (or HACK_TOKEN / TEAM_API_KEY)")
        return 1
    os.environ["LLM_NO_CACHE"] = "1"  # a real request, never a cached answer
    log(f"endpoint {llm._url()} model {llm.MODEL}")
    try:
        text = llm.chat([{"role": "user", "content": "Reply with exactly: pong"}], tag="ping", max_tokens=5)
    except llm.LLMError as e:
        log(f"FAILED: {e}")
        return 1
    log(f"reply {text!r}, tokens {llm.usage()}")


def cmd_verify(a):
    from .verify import verify
    verify(Path(a.problems), Path(a.judges), log=log)


def cmd_pack(a):
    from .submit import pack
    pack(Path(a.out), include_doubtful=a.include_doubtful, log=log)


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except AttributeError:
            pass
    ap = argparse.ArgumentParser(prog="agent")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--problems", default=str(DEFAULT_PROBLEMS))
    r.add_argument("--tasks", default="")
    r.add_argument("--tools", default="auto", choices=["auto", "manual", "llm"])
    r.add_argument("--budget", type=float, default=90.0, help="stress seconds per problem")
    r.add_argument("--no-llm", action="store_true")
    r.add_argument("--no-targeted", action="store_true")
    r.add_argument("--targeted-only", action="store_true", help="skip stress, only targeted search on open solutions")
    r.set_defaults(fn=cmd_run)
    pk = sub.add_parser("pack")
    pk.add_argument("--out", default=str(REPO / "submissions" / f"hacks-{time.strftime('%Y%m%d-%H%M%S')}.zip"))
    pk.add_argument("--include-doubtful", action="store_true")
    pk.set_defaults(fn=cmd_pack)
    es = sub.add_parser("estimate", help="Qwen token estimate, no model calls")
    es.add_argument("--problems", default=str(DEFAULT_PROBLEMS))
    es.add_argument("--tasks", default="")
    es.add_argument("--open-only", action="store_true", help="targeted cost only for still-open solutions")
    es.set_defaults(fn=cmd_estimate)
    pg = sub.add_parser("ping", help="one tiny Qwen request to check key, endpoint and proxy")
    pg.set_defaults(fn=cmd_ping)
    vf = sub.add_parser("verify", help="re-check found hacks with independent judges")
    vf.add_argument("--problems", default=str(DEFAULT_PROBLEMS))
    vf.add_argument("--judges", required=True, help="dir with <task>/validator.py and optional checker.py")
    vf.set_defaults(fn=cmd_verify)
    rp = sub.add_parser("report")
    rp.set_defaults(fn=lambda a: report.print_table(log))
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
