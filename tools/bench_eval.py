"""Evaluate counterexamples against independent CodeContests reference programs.

python tools/bench_eval.py BENCH_DIR JUDGE_DIR OUT_DIR [OUT_DIR ...]
BENCH_IDS selects comma-separated original task IDs and takes precedence over BENCH_RANGE.
BENCH_REQUIRE_VERIFIED=1 requires verified=True, two hidden judges and two consistent
executions per program. Reference agreement is evidence of validity, not a formal input check.
"""
import collections
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hb.compare import same_answer


def select_tasks(manifest):
    if "BENCH_IDS" in os.environ:
        ids = [s.strip() for s in os.environ["BENCH_IDS"].split(",")]
        unknown = set(ids) - {str(m["id"]) for m in manifest}
        if unknown or len(set(ids)) != len(ids):
            raise ValueError(f"invalid or repeated BENCH_IDS: {ids}")
        return [m for m in manifest if str(m["id"]) in ids]
    if os.environ.get("BENCH_RANGE"):
        lo, hi = map(int, os.environ["BENCH_RANGE"].split("-"))
        return [m for m in manifest if lo <= int(m["id"]) <= hi]
    return manifest


class Runner:
    def __init__(self, tmp, strict):
        self.tmp = Path(tmp)
        self.strict = strict
        self.commands = {}

    def compile(self, path):
        if path.suffix == ".py":
            compile(path.read_bytes(), str(path), "exec")
            return [sys.executable, str(path)]
        if path.suffix not in (".cpp", ".cc", ".cxx", ".c"):
            raise ValueError(f"unsupported source {path.name}")
        exe = self.tmp / f"program_{len(self.commands)}"
        for std in ("gnu++20", "gnu++17"):
            result = subprocess.run(["g++", "-O2", f"-std={std}", "-o", exe, path],
                                    capture_output=True, timeout=120)
            if result.returncode == 0:
                return [str(exe)]
        raise ValueError(f"compilation failed for {path.name}")

    def run(self, path, inp, tl):
        if path not in self.commands:
            try:
                self.commands[path] = self.compile(path)
            except (ValueError, SyntaxError, OSError, subprocess.TimeoutExpired) as exc:
                self.commands[path] = str(exc)
        cmd = self.commands[path]
        if isinstance(cmd, str):
            return "COMPILE_ERROR", b""
        first = None
        for _ in range(2 if self.strict else 1):
            try:
                p = subprocess.run(cmd, input=inp, capture_output=True, timeout=tl)
                result = ("RE" if p.returncode else "OK", p.stdout)
            except subprocess.TimeoutExpired:
                result = ("TLE", b"")
            except OSError:
                return "EXEC_ERROR", b""
            if first is None:
                first = result
            elif first[0] != result[0] or (first[0] == "OK" and not same_answer(first[1], result[1])):
                return "UNSTABLE", b""
        return first


def collect_inputs(out_dirs, strict):
    inputs, excluded = {}, {}
    for out in out_dirs:
        state = out / "state.json"
        if not state.is_file():
            continue
        records = json.loads(state.read_text())["hacks"]
        for key, record in records.items():
            path = out / "hacks" / (key + ".in")
            if strict and record.get("verified") is not True:
                if record.get("verified") is False:
                    excluded[key] = "UNSTABLE (local verification failed)"
                continue
            if path.is_file():
                inputs.setdefault(key, path)
    return inputs, excluded


def evaluate(runner, task, judges, oracles, targets, inp):
    if len(oracles) != 1 or len(targets) != 1:
        return "EVAL_ERROR (missing or ambiguous oracle/target source)"
    oracle = oracles[0]
    if runner.strict:
        sources = [oracle, *judges]
        if (len({p.stem for p in judges}) < 2 or
                len({(st.st_dev, st.st_ino) for st in (p.stat() for p in sources)}) != len(sources)):
            return "EVAL_ERROR (two independent hidden judge sources required)"
        if task.get("multi_by_statement"):
            return "EVAL_ERROR (multi-answer task needs its official checker)"
    tl = task["tl"]
    answers = []
    for source in [oracle, *judges]:
        result, out = runner.run(source, inp, tl * 4 + 1)
        if result in ("COMPILE_ERROR", "EXEC_ERROR"):
            return f"EVAL_ERROR ({source.name}: {result})"
        if result == "UNSTABLE":
            return f"UNSTABLE (reference {source.name})"
        if result != "OK":
            return f"JUDGE_ERROR ({source.name}: {result})" if runner.strict else "INVALID? (correct solutions crash/disagree)"
        if runner.strict and not out.strip():
            return f"JUDGE_ERROR ({source.name}: empty output)"
        answers.append(out)
    if not all(same_answer(answers[0], out) for out in answers[1:]):
        return "INVALID? (correct solutions crash/disagree)"
    result, out = runner.run(targets[0], inp, tl * 2 + 0.5)
    if result in ("COMPILE_ERROR", "EXEC_ERROR"):
        return f"EVAL_ERROR ({targets[0].name}: {result})"
    if result == "UNSTABLE":
        return "UNSTABLE (target)"
    if result == "TLE":
        return "TLE (speed dependent)"
    if result == "RE":
        return "CONFIRMED RE"
    return "NOT REPRODUCED" if same_answer(answers[0], out) else "CONFIRMED WA"


def main(bench, jud, outs):
    strict = os.environ.get("BENCH_REQUIRE_VERIFIED") == "1"
    man = select_tasks(json.loads((jud / "manifest.json").read_text()))
    inputs, excluded = collect_inputs(outs, strict)
    res, by = {}, {}
    with tempfile.TemporaryDirectory() as tmp:
        runner = Runner(tmp, strict)
        for m in man:
            tid = str(m["id"])
            oracles = list((bench / tid).glob(f"{tid}-correct.*"))
            judges = sorted((jud / tid).glob("judge*.*"))
            confirmed = 0
            for target in m["targets"]:
                key = f"{tid}-{target['sol']}"
                status = excluded.get(key, "not found")
                if key in inputs:
                    targets = list((bench / tid).glob(key + ".*"))
                    try:
                        status = evaluate(runner, m, judges, oracles, targets, inputs[key].read_bytes())
                    except OSError as exc:
                        status = f"EVAL_ERROR ({exc})"
                res[key] = status
                confirmed += status.startswith("CONFIRMED")
                difficulty = target.get("difficulty")
                if difficulty:
                    group = "multi-answer statement (exact check unsafe)" if m.get("multi_by_statement") else difficulty
                    counts = by.setdefault(group, [0, 0])
                    counts[0] += status.startswith("CONFIRMED")
                    counts[1] += 1
            print(f"{tid:>3} {m['rating']:>5} {confirmed}/{len(m['targets'])}  {m['name'][:50]}")
    counts = collections.Counter(s.split(" (")[0] for s in res.values())
    total = len(res)
    confirmed = counts["CONFIRMED WA"] + counts["CONFIRMED RE"]
    tle = counts["TLE"]
    bad = total - confirmed - tle - counts["not found"]
    print(f"\ntargets {total}: confirmed {confirmed} ({confirmed / max(total, 1):.1%}), "
          f"TLE {tle}, invalid/not reproduced/evaluation errors {bad}, not found {counts['not found']}")
    clean = [v for k, v in by.items() if not k.startswith("multi")]
    if clean:
        cc, ct = map(sum, zip(*clean))
        print(f"MAIN (exact-answer tasks only): {cc}/{ct} ({cc / max(ct, 1):.1%})")
    for name, (c, n) in by.items():
        print(f"  {name:19s}: {c}/{n} ({c / max(n, 1):.1%})")
    summary = {"targets": total, "confirmed": confirmed, "tle": tle, "bad": bad, "per_target": res,
               "counts": dict(counts), "task_ids": [str(m["id"]) for m in man], "require_verified": strict}
    (outs[0] / "bench_eval.json").write_text(json.dumps(summary, indent=1) + "\n")


if __name__ == "__main__":
    if len(sys.argv) < 4:
        sys.exit("usage: python bench_eval.py BENCH_DIR JUDGE_DIR OUT_DIR [OUT_DIR ...]")
    main(Path(sys.argv[1]), Path(sys.argv[2]), [Path(p) for p in sys.argv[3:]])
