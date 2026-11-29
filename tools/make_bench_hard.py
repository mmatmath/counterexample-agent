"""HARD variant: targets pass the statement samples and fail on < 20% of dataset tests.
Build a VERIFIED counterexample benchmark from CodeContests (Codeforces problems), automatically.

For every problem (CF, rating 800-2000, not interactive):
  * the oracle and 2 independent "judge" correct solutions must reproduce the dataset's expected outputs on all
    sampled dataset tests (token compare, float tolerance). If they disagree with each other or with the expected
    outputs, the problem may have several correct answers -> excluded (no trusted checker for it);
  * a wrong solution is a TARGET only if it gives WA or RE on at least one dataset test (so a counterexample
    provably exists); solutions failing only by time are excluded (server-speed dependent);
  * problems with >= 3 targets are kept, up to 5 targets each.
The agent sees only bench/<id>/ (statement + oracle + wrong solutions). Judges, dataset tests and witnesses go to
bench_judges/<id>/ and are used only by tools/bench_eval.py.
usage: python make_bench.py OUT_DIR JUDGE_DIR MAX_TASKS parquet...
"""
import concurrent.futures as cf
import json, os, random, re, shutil, subprocess, sys, tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from hb.compare import same_answer

from tools.bench_inputs import benchmark_inputs

args = benchmark_inputs(include_manifest=True)
OUT, JUD, MAXT, FILES = args.out_dir, args.judge_dir, args.max_tasks, args.files

import pyarrow.parquet as pq
EXT = {2: "cpp", 3: "py"}
HOLD = args.holdout.expanduser()
held = set()
for d in os.listdir(HOLD):
    m = re.search(r"^# (.+)$", open(f"{HOLD}/{d}/statement.md").read(), re.M)
    if m:
        held.add(m.group(1).strip())
if args.exclude_manifest.is_file():
    with args.exclude_manifest.open(encoding="utf-8") as manifest:
        held |= {m["name"].strip() for m in json.load(manifest)}
TMP = tempfile.mkdtemp(prefix="bench_build_")


def build(lang, src, name):
    if lang == 3:
        p = f"{TMP}/{name}.py"; open(p, "w").write(src); return ["python3", p]
    p = f"{TMP}/{name}.cpp"; open(p, "w").write(src)
    r = subprocess.run(["g++", "-O2", "-std=gnu++17", "-o", f"{TMP}/{name}", p], capture_output=True, timeout=120)
    return [f"{TMP}/{name}"] if r.returncode == 0 else None


def run(cmd, inp, tl):
    try:
        r = subprocess.run(cmd, input=inp, capture_output=True, timeout=tl)
        return ("RE" if r.returncode else "OK"), r.stdout
    except subprocess.TimeoutExpired:
        return "TLE", b""


def tests_of(r, cap=40):
    out = []
    for key in ("public_tests", "private_tests", "generated_tests"):
        t = r.get(key) or {}
        for i, o in zip(t.get("input") or [], t.get("output") or []):
            if len(i) <= 1_000_000:
                out.append((i.encode(), o.encode()))
    return out[:cap]


def process(args):
    idx, r = args
    rnd = random.Random(idx)
    tl = float((r["time_limit"] or {}).get("seconds") or 2) + ((r["time_limit"] or {}).get("nanos") or 0) / 1e9
    tests = tests_of(r)
    if len(tests) < 3:
        return None
    sol, bad = r["solutions"], r["incorrect_solutions"]
    good = [(l, s) for l, s in zip(sol["language"], sol["solution"]) if l in EXT and len(s) < 20000]
    good.sort(key=lambda x: x[0] != 2)       # C++ first: fast oracle
    goods = []
    for j, (l, s) in enumerate(good[:8]):
        cmd = build(l, s, f"g{idx}_{j}")
        if not cmd:
            continue
        okall = True
        for inp, exp in tests:
            st, out = run(cmd, inp, tl * 4 + 1)
            if st != "OK" or not same_answer(exp, out):
                okall = False
                break
        if okall:
            goods.append((l, s, cmd))
        if len(goods) == 3:
            break
    if len(goods) < 3:
        return None          # also catches multiple-answer problems (correct solutions disagree with expected)
    wr = [(l, s) for l, s in zip(bad["language"], bad["solution"]) if l in EXT and len(s) < 12000]
    rnd.shuffle(wr)
    # HARD targets only: pass every public (statement) test and fail on fewer than 20% of the dataset tests,
    # i.e. only special inputs break them (easy "fails almost everywhere" solutions inflate metrics)
    n_pub = min(len((r.get("public_tests") or {}).get("input") or []), len(tests))
    targets = []
    for j, (l, s) in enumerate(wr[:30]):
        cmd = build(l, s, f"w{idx}_{j}")
        if not cmd:
            continue
        fails, first = 0, None
        for k, (inp, exp) in enumerate(tests):
            st, out = run(cmd, inp, tl * 2 + 0.5)
            bad = st == "RE" or (st == "OK" and not same_answer(exp, out))
            if st == "TLE":
                bad = False                   # speed-only failures are not targets
            if bad:
                fails += 1
                if first is None:
                    first = ("RE" if st == "RE" else "WA", k)
                if k < n_pub or fails >= 0.2 * len(tests):
                    first = None
                    break
        if first:
            targets.append((l, s, first + (round(fails / len(tests), 3),)))
        if len(targets) == 5:
            break
    if len(targets) < 2:
        return None
    return dict(name=r["name"], rating=r["cf_rating"], tl=tl,
                ml=(r["memory_limit_bytes"] or 256 * 2**20) // 2**20, description=r["description"],
                goods=[(l, s) for l, s, _ in goods], targets=targets, tests=[(i.decode(), o.decode()) for i, o in tests])


rows = []
for f in FILES:
    t = pq.read_table(f, columns=["name", "description", "source", "cf_rating", "time_limit", "memory_limit_bytes",
                                  "solutions", "incorrect_solutions", "public_tests", "private_tests",
                                  "generated_tests"]).to_pylist()
    for r in t:
        if r["source"] != 2 or not (800 <= (r["cf_rating"] or 0) <= 2000):
            continue
        if r["name"].strip() in held or "interact" in r["description"].lower():
            continue
        rows.append(r)
print("candidate problems:", len(rows), flush=True)
random.Random(2026).shuffle(rows)
shutil.rmtree(OUT, ignore_errors=True); shutil.rmtree(JUD, ignore_errors=True)
os.makedirs(OUT); os.makedirs(JUD)
manifest, n = [], 0
with cf.ProcessPoolExecutor(24) as ex:
    for res in ex.map(process, list(enumerate(rows[:MAXT * 4])), chunksize=1):
        if res is None or n >= MAXT:
            continue
        n += 1
        d, j = f"{OUT}/{n}", f"{JUD}/{n}"
        os.makedirs(d); os.makedirs(f"{j}/tests")
        open(f"{d}/statement.md", "w").write(f"Time limit: {res['tl']:g} seconds\nMemory limit: {res['ml']} megabytes\n\n"
                                             f"# {res['name']}\n\n{res['description']}\n")
        (l0, s0), *judges = res["goods"]
        open(f"{d}/{n}-correct.{EXT[l0]}", "w").write(s0)
        for k, (l, s) in enumerate(judges, 1):
            open(f"{j}/judge{k}.{EXT[l]}", "w").write(s)
        tg = []
        for k, (l, s, (kind, ti, rate)) in enumerate(res["targets"], 1):
            open(f"{d}/{n}-{k}.{EXT[l]}", "w").write(s)
            tg.append({"sol": k, "lang": EXT[l], "dataset_failure": kind, "witness_test": ti, "fail_rate": rate})
        for k, (i, o) in enumerate(res["tests"]):
            open(f"{j}/tests/{k}.in", "w").write(i); open(f"{j}/tests/{k}.out", "w").write(o)
        manifest.append({"id": str(n), "name": res["name"], "rating": res["rating"], "tl": res["tl"], "targets": tg,
                         "oracle_lang": EXT[l0]})
        print(n, res["name"], "rating", res["rating"], "targets", len(tg), [t["dataset_failure"] for t in tg], flush=True)
json.dump(manifest, open(f"{JUD}/manifest.json", "w"), indent=1, ensure_ascii=False)
print("tasks:", n, "targets:", sum(len(m["targets"]) for m in manifest))
