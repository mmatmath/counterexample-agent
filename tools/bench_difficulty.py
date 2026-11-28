"""Difficulty of benchmark targets: on what share of the dataset tests does each wrong solution fail?
'easy' = fails >= 50% of tests, 'medium' = 20-50%, 'hard' = < 20% of tests (only special inputs break it)."""
import concurrent.futures as cf, glob, json, os, subprocess, sys, tempfile, collections
sys.path.insert(0, os.path.expanduser("~/hack/hackbot"))
from hb.compare import same_answer
H = os.path.expanduser("~/hack")
bench, jud = sys.argv[1], sys.argv[2]
man = json.load(open(f"{jud}/manifest.json"))
tmp = tempfile.mkdtemp()


def cmd_of(path, tag):
    if path.endswith(".py"):
        return ["python3", path]
    exe = f"{tmp}/{tag}"
    subprocess.run(["g++", "-O2", "-std=gnu++17", "-o", exe, path], capture_output=True)
    return [exe]


def one(args):
    m, t = args
    tid = m["id"]
    w = glob.glob(f"{bench}/{tid}/{tid}-{t['sol']}.*")[0]
    cmd = cmd_of(w, f"{tid}_{t['sol']}")
    tests = sorted(glob.glob(f"{jud}/{tid}/tests/*.in"), key=lambda p: int(os.path.basename(p)[:-3]))
    fails = 0
    for p in tests:
        exp = open(p[:-3] + ".out", "rb").read()
        try:
            r = subprocess.run(cmd, stdin=open(p, "rb"), capture_output=True, timeout=m["tl"] * 2 + 0.5)
            bad = r.returncode != 0 or not same_answer(exp, r.stdout)
        except subprocess.TimeoutExpired:
            bad = True
        fails += bad
    return f"{tid}-{t['sol']}", fails / len(tests)


jobs = [(m, t) for m in man for t in m["targets"]]
with cf.ThreadPoolExecutor(24) as ex:
    rates = dict(ex.map(one, jobs))
cls = lambda r: "easy" if r >= 0.5 else "medium" if r >= 0.2 else "hard"
print(collections.Counter(cls(r) for r in rates.values()))
json.dump(rates, open(f"{jud}/fail_rates.json", "w"), indent=1)
