"""Independent evaluation of hacks on the CodeContests benchmark (tools/make_bench.py).
A hack <id>-<k>.in is CONFIRMED if the oracle and both hidden judge solutions finish without error and agree
(validity proxy: invalid inputs usually make correct solutions crash or disagree), and the target solution
crashes or gives a different answer. TLE hacks are counted separately (machine-speed dependent).
usage: python bench_eval.py BENCH_DIR JUDGE_DIR OUT_DIR [OUT_DIR ...]  -> prints a table, writes OUT_DIR0/bench_eval.json"""
import glob, json, os, subprocess, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from hb.compare import same_answer

bench, jud, outs = sys.argv[1], sys.argv[2], sys.argv[3:]
man = json.load(open(f"{jud}/manifest.json"))
if os.environ.get("BENCH_RANGE"):   # evaluate only the tasks that were run, e.g. 1-20
    lo, hi = map(int, os.environ["BENCH_RANGE"].split("-"))
    man = [m for m in man if lo <= int(m["id"]) <= hi]
tmp = tempfile.mkdtemp()
_cache = {}


def cmd_of(path):
    if path in _cache:
        return _cache[path]
    if path.endswith(".py"):
        c = ["python3", path]
    else:
        exe = os.path.join(tmp, str(len(_cache)))
        c = None
        for std in ("-std=gnu++20", "-std=gnu++17"):     # same as the agent (hb/execute.py)
            if subprocess.run(["g++", "-O2", std, "-o", exe, path], capture_output=True).returncode == 0:
                c = [exe]
                break
    _cache[path] = c
    return c


def run(path, inp, tl):
    try:
        r = subprocess.run(cmd_of(path), input=inp, capture_output=True, timeout=tl)
        return ("RE" if r.returncode else "OK"), r.stdout
    except subprocess.TimeoutExpired:
        return "TLE", b""


hacks = {}
for o in outs:
    st = os.path.join(o, "state.json")
    if os.path.exists(st):
        for k, v in json.load(open(st))["hacks"].items():
            f = os.path.join(o, "hacks", k + ".in")
            if k not in hacks and os.path.exists(f):
                hacks[k] = (v, f)
res, rows = {}, []
tot = conf = tle = bad = 0
for m in man:
    tid = m["id"]
    oracle = glob.glob(f"{bench}/{tid}/{tid}-correct.*")[0]
    judges = sorted(glob.glob(f"{jud}/{tid}/judge*.*"))
    c_t = 0
    for t in m["targets"]:
        key = f"{tid}-{t['sol']}"
        tot += 1
        if key not in hacks:
            res[key] = "not found"; continue
        v, f = hacks[key]
        inp = open(f, "rb").read()
        tl = m["tl"]
        outs_ok = [run(p, inp, tl * 4 + 1) for p in [oracle] + judges]
        if any(s != "OK" for s, _ in outs_ok) or not all(same_answer(outs_ok[0][1], o) for _, o in outs_ok[1:]):
            res[key] = "INVALID? (correct solutions crash/disagree)"; bad += 1; continue
        w = glob.glob(f"{bench}/{tid}/{tid}-{t['sol']}.*")[0]
        s, out = run(w, inp, tl * 2 + 0.5)
        if s == "RE" or (s == "OK" and not same_answer(outs_ok[0][1], out)):
            res[key] = f"CONFIRMED {s if s == 'RE' else 'WA'}"; conf += 1; c_t += 1
        elif s == "TLE":
            res[key] = "TLE (speed dependent)"; tle += 1
        else:
            res[key] = "NOT REPRODUCED"; bad += 1
    rows.append((tid, m["name"], m["rating"], len(m["targets"]), c_t))
for tid, name, rating, n, c in rows:
    print(f"{tid:>3} {rating:>5} {c}/{n}  {name[:50]}")
print(f"\ntargets {tot}: confirmed {conf} ({conf / max(tot, 1):.1%}), TLE {tle}, invalid/not reproduced {bad}, "
      f"not found {tot - conf - tle - bad}")
by = {}
for m in man:
    for t in m["targets"]:
        d = t.get("difficulty")
        if d:
            grp = "multi-answer statement (exact check unsafe)" if m.get("multi_by_statement") else d
            c = by.setdefault(grp, [0, 0])
            c[1] += 1
            c[0] += res.get(f"{m['id']}-{t['sol']}", "").startswith("CONFIRMED")
clean = [(k, v) for k, v in by.items() if not k.startswith("multi")]
if clean:
    cc, ct = sum(v[0] for _, v in clean), sum(v[1] for _, v in clean)
    print(f"MAIN (exact-answer tasks only): {cc}/{ct} ({cc / max(ct, 1):.1%})")
for d in ("easy", "medium", "hard", "hacked-passes-tests", "multi-answer statement (exact check unsafe)"):
    if d in by:
        print(f"  {d:19s}: {by[d][0]}/{by[d][1]} ({by[d][0] / max(by[d][1], 1):.1%})")
json.dump({"targets": tot, "confirmed": conf, "tle": tle, "bad": bad, "per_target": res},
          open(os.path.join(outs[0], "bench_eval.json"), "w"), indent=1)
