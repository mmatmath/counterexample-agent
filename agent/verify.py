"""Independent verification of found hacks with judges the agent never saw.

    judges/<task>/validator.py   reads a test on stdin, exit 0 if valid
    judges/<task>/checker.py     IN OUT REF -> exit 0 if OUT is accepted (optional:
                                 without it outputs are compared token by token)
A hack is confirmed when the judge validator accepts the test and the solution
fails on it (wrong per the judge checker, crash, or time limit) while the
reference passes.
"""
from __future__ import annotations

import json
from pathlib import Path

from .problem import list_problems, load_problem
from .stress import TL_FACTOR, run_timeout
from .tools import WORK, Tools


def verify(problems_root: Path, judges_root: Path, log=print) -> dict:
    summary = {"confirmed": 0, "rejected": 0, "no_judge": 0, "rows": []}
    for d in list_problems(problems_root):
        jd = judges_root / d.name
        meta = WORK / d.name / "hacks.json"
        if not meta.exists():
            continue
        if not (jd / "validator.py").exists():
            summary["no_judge"] += 1
            continue
        p = load_problem(d)
        chk = jd / "checker.py"
        judge = Tools(jd, "judge", jd / "validator.py", jd / "validator.py", chk if chk.exists() else None)
        for sid, h in json.loads(meta.read_text(encoding="utf-8")).items():
            test = (WORK / d.name / "hacks" / p.hack_name(sid)).read_bytes()
            ok, why = judge.is_valid(test)
            verdict = None
            if not ok:
                reason = f"judge validator rejects the test: {why[:100]}"
            else:
                ref = p.reference.run(test, timeout=run_timeout(p))
                rok, _ = judge.judge(test, ref.stdout, ref.stdout)
                if ref.status != "OK" or not rok:
                    reason = f"reference fails under the judge: {ref.short()}"
                else:
                    res = p.solutions[sid].run(test, timeout=run_timeout(p))
                    if res.status == "TL" or (res.cpu or 0) > p.time_limit * TL_FACTOR:
                        verdict, reason = "TL", res.short()
                    elif res.status != "OK":
                        verdict, reason = "RE", res.short()
                    else:
                        sok, swhy = judge.judge(test, res.stdout, ref.stdout)
                        verdict, reason = (None, "solution is accepted by the judge") if sok else ("WA", swhy[:100])
            good = verdict is not None
            summary["confirmed" if good else "rejected"] += 1
            summary["rows"].append({"hack": f"{d.name}-{sid}", "agent": h["verdict"], "judge": verdict or "-",
                                    "confirmed": good, "reason": reason})
            log(f"  {d.name}-{sid:<4} agent {h['verdict']:<3} judge {verdict or '-':<3} "
                f"{'OK ' if good else 'NO '} {reason[:90]}")
    log(f"confirmed {summary['confirmed']}, rejected {summary['rejected']}, tasks without judges {summary['no_judge']}")
    (WORK / "verify.json").write_text(json.dumps(summary, indent=1, ensure_ascii=False), encoding="utf-8")
    return summary
