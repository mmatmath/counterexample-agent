"""results.csv: one row per solution, rebuilt from work/<t>/hacks.json."""
from __future__ import annotations

import csv
import json

from .tools import WORK

FIELDS = ["problem", "solution", "status", "verdict", "method", "tests", "seconds",
          "test_bytes", "tokens_in", "tokens_out", "detail", "official"]


def _rows_path():
    return WORK / "runs.json"


def record(p, session, stats):
    """Remember the latest run of a problem: which solutions exist and the stress numbers."""
    path = _rows_path()
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    data[p.tid] = {"solutions": list(p.solutions), "tests": session.tests_total,
                   "seconds": round(stats.seconds, 1), "tools": session.tools.source if session.tools else ""}
    path.write_text(json.dumps(data, indent=1), encoding="utf-8")


def rows():
    runs = json.loads(_rows_path().read_text(encoding="utf-8")) if _rows_path().exists() else {}
    official = {}
    off = WORK / "official.json"
    if off.exists():
        official = json.loads(off.read_text(encoding="utf-8"))
    tokens = {}
    tok = WORK / "tokens_by_hack.json"
    if tok.exists():
        tokens = json.loads(tok.read_text(encoding="utf-8"))
    out = []
    for tid in sorted(runs, key=lambda t: (len(t), t)):
        meta = WORK / tid / "hacks.json"
        hacks = json.loads(meta.read_text(encoding="utf-8")) if meta.exists() else {}
        for sid in runs[tid]["solutions"]:
            h = hacks.get(sid)
            key = f"{tid}-{sid}"
            ti, to = tokens.get(key, [0, 0])
            if h:
                status = "hacked" if h["reliable"] else "doubtful"
                out.append({"problem": tid, "solution": sid, "status": status, "verdict": h["verdict"],
                            "method": h["method"], "tests": h["found_after_tests"],
                            "seconds": h["found_after_s"], "test_bytes": h["test_size"],
                            "tokens_in": ti, "tokens_out": to, "detail": h["detail"][:120],
                            "official": official.get(key, "")})
            else:
                out.append({"problem": tid, "solution": sid, "status": "open", "verdict": "",
                            "method": "", "tests": runs[tid]["tests"], "seconds": runs[tid]["seconds"],
                            "test_bytes": "", "tokens_in": ti, "tokens_out": to, "detail": "",
                            "official": official.get(key, "")})
    return out


def write_csv():
    rs = rows()
    with open(WORK / "results.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, FIELDS)
        w.writeheader()
        w.writerows(rs)


def print_table(log=print):
    rs = rows()
    if not rs:
        log("no results yet")
        return
    log("")
    log(f"{'sol':<7}{'status':<10}{'verdict':<8}{'method':<16}{'tests':>6}{'sec':>7}{'bytes':>8}")
    for r in rs:
        log(f"{r['problem'] + '-' + r['solution']:<7}{r['status']:<10}{r['verdict']:<8}{r['method']:<16}"
            f"{r['tests']:>6}{r['seconds']:>7}{str(r['test_bytes']):>8}")
    hacked = sum(r["status"] == "hacked" for r in rs)
    doubt = sum(r["status"] == "doubtful" for r in rs)
    log(f"hacked {hacked}/{len(rs)}, doubtful {doubt}, open {len(rs) - hacked - doubt}")
