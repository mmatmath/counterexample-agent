"""Benchmark from REAL Codeforces hacks: every target is a submission that another contestant successfully hacked
(verdict CHALLENGED), not just a solution that fails some dataset test.

Sources:
  * Codehacks (Hort & Moonen, ICST 2025, CC BY 4.0, doi:10.6084/m9.figshare.24773754): successful hacks with the
    hack input, the jury answer and the solution verdict; source code of 2196 hacked submissions;
  * CodeContests (DeepMind): statements, dataset tests and correct solutions of the same problems (oracle + judges).

Selection, per problem (not interactive):
  * oracle and 2 judges: correct CodeContests solutions that reproduce the dataset's expected outputs on all sampled
    tests AND the Codeforces jury answer on every usable hack input of the problem (otherwise: several correct answers
    or a truncated hack input -> excluded);
  * target: a hacked C++ / Python 3 submission whose failure REPRODUCES here (WA or RE against the oracle) on its own
    hack input or on another hack input / dataset test of the problem. Time-only hacks are dropped (machine dependent);
  * labels: `passes_dataset_tests` (the submission passes every sampled dataset test, i.e. only a hack catches it --
    the class the contest is about), `own_hack_reproduces`, the Codeforces solution verdict of the hack;
  * up to 5 targets per problem, those passing all dataset tests first.
The agent sees bench/<id>/ (statement + oracle + targets). Judges, dataset tests and hack inputs (witnesses) go to
judges/<id>/ and are used only by tools/bench_eval.py.
usage: python make_bench_hacks.py OUT_DIR JUDGE_DIR MAX_TASKS CODEHACKS_DIR parquet...
"""
import collections
import concurrent.futures as cf
import json, os, random, re, shutil, subprocess, sys, tempfile
import pyarrow.parquet as pq

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from hb.compare import same_answer

OUT, JUD, MAXT, CH = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]
FILES = sys.argv[5:]
EXT = {2: "cpp", 3: "py"}
TMP = tempfile.mkdtemp(prefix="bench_hacks_")


def lang_of(name):
    n = name.lower()
    if "c++" in n or "clang" in n:
        return 2
    if "python 3" in n or "pypy 3" in n:
        return 3
    return None


def norm(s):
    return s.replace("\r\n", "\n").replace("\r", "\n")


# ---------------- Codehacks: hacked submissions with code, their hack input and the jury answer ----------------
sub_code = json.load(open(f"{CH}/submissionCode.json"))
by_sub = {}
for line in open(f"{CH}/submissionUrls.txt"):
    m = re.match(r"\s*(\d+)\s+(\d+)\s+/contest/\d+/submission/(\d+)", line)
    if m:
        by_sub[int(m.group(3))] = int(m.group(2))
want = {by_sub.get(int(s["submissionID"])) for s in sub_code}
hacks = {h["id"]: h for h in json.load(open(f"{CH}/codehacks.json")) if h["id"] in want}
PROTO = re.compile(r"Solution verdict:\n(\w+).*?\nInput:\n(.*?)\n\nOutput:\n(.*?)\n\nAnswer:\n(.*?)\n\nTime:", re.S)
per_problem = collections.defaultdict(list)
for s in sub_code:
    h = hacks.get(by_sub.get(int(s["submissionID"])))
    lang = lang_of(s["programmingLanguage"])
    if not h or lang is None or len(s["sourceCode"]) > 20000:
        continue
    m = PROTO.search(h["judgeProtocol"]["protocol"])
    if not m:
        continue
    verdict, inp, _, ans = m.groups()
    per_problem[(int(h["problem"]["contestId"]), str(h["problem"]["index"]))].append(dict(
        lang=lang, code=norm(s["sourceCode"]), verdict=verdict, inp=norm(inp).strip() + "\n", ans=norm(ans),
        hack_id=h["id"], submission=int(s["submissionID"]), rating=h["problem"].get("rating")))
print("hacked submissions (C++/Python 3):", sum(map(len, per_problem.values())), "problems:", len(per_problem), flush=True)


def build(lang, src, name):
    if lang == 3:
        p = f"{TMP}/{name}.py"; open(p, "w").write(src); return ["python3", p]
    p = f"{TMP}/{name}.cpp"; open(p, "w").write(src)
    for std in ("-std=gnu++20", "-std=gnu++17"):      # exactly what the agent (hb/execute.py) can compile
        r = subprocess.run(["g++", "-O2", std, "-o", f"{TMP}/{name}", p], capture_output=True, timeout=120)
        if r.returncode == 0:
            return [f"{TMP}/{name}"]
    return None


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
    idx, r, subs = args
    rnd = random.Random(idx)
    tl = float((r["time_limit"] or {}).get("seconds") or 2) + ((r["time_limit"] or {}).get("nanos") or 0) / 1e9
    tests = tests_of(r)
    if len(tests) < 3:
        return None
    # hack inputs of this problem with the Codeforces jury answer: extra checks for the oracle, and witnesses
    hk = [(s["inp"].encode(), s["ans"].encode()) for s in subs if len(s["inp"]) < 1_000_000]
    hk = list(dict.fromkeys(hk))[:60]
    sol = r["solutions"]
    good = [(l, s) for l, s in zip(sol["language"], sol["solution"]) if l in EXT and len(s) < 20000]
    good.sort(key=lambda x: x[0] != 2)
    goods = []
    for j, (l, s) in enumerate(good[:10]):
        cmd = build(l, s, f"g{idx}_{j}")
        if not cmd:
            continue
        ok = all(st == "OK" and same_answer(exp, out) for st, out, exp in
                 ((*run(cmd, i, tl * 4 + 1), e) for i, e in tests + hk))
        if ok:
            goods.append((l, s, cmd))
        if len(goods) == 3:
            break
    if len(goods) < 3:
        return None
    oracle = goods[0][2]
    witnesses = [(i, e) for i, e in hk] + tests
    rnd.shuffle(subs)
    cands = []
    for j, s in enumerate(subs[:30]):
        cmd = build(s["lang"], s["code"], f"w{idx}_{j}")
        if not cmd:
            continue
        own = s["inp"].encode()
        st, out = run(cmd, own, tl * 2 + 0.5)
        own_rep = st == "RE" or (st == "OK" and not same_answer(s["ans"].encode(), out))
        fails, first_fail = 0, None
        for i, e in tests:
            st, out = run(cmd, i, tl * 2 + 0.5)
            if st == "RE" or (st == "OK" and not same_answer(e, out)):
                fails += 1
                first_fail = first_fail or i
        witness = own if own_rep else None
        if witness is None:
            for i, e in hk:
                st, out = run(cmd, i, tl * 2 + 0.5)
                if st == "RE" or (st == "OK" and not same_answer(e, out)):
                    witness = i
                    break
        if witness is None and fails == 0:
            continue                      # the hack does not reproduce here (time-only, 32-bit specific ...)
        if witness is None:
            witness = first_fail
        cands.append(dict(lang=s["lang"], code=s["code"], verdict=s["verdict"], hack_id=s["hack_id"],
                          submission=s["submission"], own_rep=own_rep, fail_rate=round(fails / len(tests), 3),
                          passes=fails == 0, witness=witness.decode(errors="replace")))
    cands.sort(key=lambda c: (not c["passes"], c["fail_rate"]))
    targets = cands[:5]
    if not targets:
        return None
    return dict(name=r["name"], rating=r["cf_rating"], cf=f"{r['cf_contest_id']}{r['cf_index']}", tl=tl,
                ml=(r["memory_limit_bytes"] or 256 * 2**20) // 2**20, description=r["description"],
                goods=[(l, s) for l, s, _ in goods], targets=targets,
                tests=[(i.decode(), o.decode()) for i, o in tests], hacks=[(i.decode(), o.decode()) for i, o in hk])


need = set(per_problem)
contests = sorted({c for c, _ in need})
rows = []
for f in FILES:
    t = pq.read_table(f, columns=["name", "description", "source", "cf_rating", "cf_contest_id", "cf_index",
                                  "time_limit", "memory_limit_bytes", "solutions", "public_tests", "private_tests",
                                  "generated_tests"], filters=[("cf_contest_id", "in", contests)]).to_pylist()
    for r in t:
        key = (int(r["cf_contest_id"]), str(r["cf_index"]))
        if r["source"] == 2 and key in need and "interact" not in r["description"].lower():
            rows.append((r, per_problem[key]))
            need.discard(key)
print("problems found in CodeContests:", len(rows), flush=True)
rows.sort(key=lambda x: (x[0]["cf_contest_id"], x[0]["cf_index"]))
shutil.rmtree(OUT, ignore_errors=True); shutil.rmtree(JUD, ignore_errors=True)
os.makedirs(OUT); os.makedirs(JUD)
manifest, n = [], 0
with cf.ProcessPoolExecutor(int(os.environ.get("BUILD_PROCS", 12))) as ex:
    for res in ex.map(process, [(k, r, subs) for k, (r, subs) in enumerate(rows)], chunksize=1):
        if res is None or n >= MAXT:
            continue
        n += 1
        d, j = f"{OUT}/{n}", f"{JUD}/{n}"
        os.makedirs(d); os.makedirs(f"{j}/tests"); os.makedirs(f"{j}/hacks")
        open(f"{d}/statement.md", "w").write(f"Time limit: {res['tl']:g} seconds\nMemory limit: {res['ml']} megabytes\n\n"
                                             f"# {res['name']}\n\n{res['description']}\n")
        (l0, s0), *judges = res["goods"]
        open(f"{d}/{n}-correct.{EXT[l0]}", "w").write(s0)
        for k, (l, s) in enumerate(judges, 1):
            open(f"{j}/judge{k}.{EXT[l]}", "w").write(s)
        tg = []
        for k, t in enumerate(res["targets"], 1):
            open(f"{d}/{n}-{k}.{EXT[t['lang']]}", "w").write(t["code"])
            open(f"{j}/hacks/{n}-{k}.witness.in", "w").write(t["witness"])
            diff = "hacked-passes-tests" if t["passes"] else ("hard" if t["fail_rate"] < 0.2 else
                                                               "medium" if t["fail_rate"] < 0.5 else "easy")
            tg.append({"sol": k, "lang": EXT[t["lang"]], "cf_hack_id": t["hack_id"], "cf_submission": t["submission"],
                       "cf_hack_verdict": t["verdict"], "own_hack_reproduces": t["own_rep"],
                       "passes_dataset_tests": t["passes"], "fail_rate": t["fail_rate"], "difficulty": diff})
        for k, (i, o) in enumerate(res["tests"]):
            open(f"{j}/tests/{k}.in", "w").write(i); open(f"{j}/tests/{k}.out", "w").write(o)
        manifest.append({"id": str(n), "name": res["name"], "cf": res["cf"], "rating": res["rating"], "tl": res["tl"],
                         "targets": tg, "oracle_lang": EXT[l0], "hack_inputs": len(res["hacks"])})
        print(n, res["cf"], res["name"], "rating", res["rating"], "targets", len(tg),
              sum(t["passes_dataset_tests"] for t in tg), "pass all tests", flush=True)
json.dump(manifest, open(f"{JUD}/manifest.json", "w"), indent=1, ensure_ascii=False)
T = [t for m in manifest for t in m["targets"]]
print("tasks:", n, "targets:", len(T), "passing all dataset tests:", sum(t["passes_dataset_tests"] for t in T),
      "own hack reproduces:", sum(t["own_hack_reproduces"] for t in T))
