"""Difficulty of benchmark targets: on what share of the dataset tests does each wrong solution fail?
'easy' = fails >= 50% of tests, 'medium' = 20-50%, 'hard' = < 20% of tests (only special inputs break it)."""
import argparse
import concurrent.futures as cf, glob, json, os, subprocess, sys, tempfile, collections
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from hb.compare import same_answer
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("tasks", type=Path)
parser.add_argument("judges", type=Path)
parser.add_argument("output", type=Path, help="new output JSON for the measured failure rates")
parser.add_argument("--workers", type=int, default=4)
args = parser.parse_args()
if args.output.exists() or args.workers < 1:
    parser.error("use a new output file and positive --workers")
bench, jud = args.tasks, args.judges
man = json.load(open(f"{jud}/manifest.json"))
scratch = tempfile.TemporaryDirectory(prefix="bench-difficulty-")
tmp = scratch.name


def cmd_of(path, tag):
    if path.endswith(".py"):
        return ["python3", path]
    exe = f"{tmp}/{tag}"
    subprocess.run(["g++", "-O2", "-std=gnu++17", "-o", exe, path], capture_output=True, check=True)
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
with cf.ThreadPoolExecutor(args.workers) as ex:
    rates = dict(ex.map(one, jobs))
cls = lambda r: "easy" if r >= 0.5 else "medium" if r >= 0.2 else "hard"
print(collections.Counter(cls(r) for r in rates.values()))
with args.output.open("x") as output:
    json.dump(rates, output, indent=1)
    output.write("\n")
scratch.cleanup()
