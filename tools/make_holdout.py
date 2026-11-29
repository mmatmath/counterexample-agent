# Build a HELD-OUT benchmark from CodeContests test split, automatically (we never read these tasks).
import argparse
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hb.config import setting

parser = argparse.ArgumentParser(description="Build held-out tasks from the CodeContests test split.")
parser.add_argument("--source", type=Path, default=setting("HB_HOLDOUT_PARQUET"), help="Test-split parquet file.")
parser.add_argument("--out", type=Path, default=setting("HB_BENCH_HOLDOUT") or "holdout",
                    help="Output directory for held-out tasks.")
args = parser.parse_args()
out = args.out.expanduser()

import pyarrow.parquet as pq
t = pq.read_table(args.source.expanduser(),
                  columns=["name", "description", "source", "difficulty", "cf_rating", "time_limit",
                           "memory_limit_bytes", "solutions", "incorrect_solutions"]).to_pylist()
EXT = {2: "cpp", 3: "py"}
cands = []
for r in t:
    if r["source"] != 2:            # 2 = CODEFORCES
        continue
    rating = r["cf_rating"] or 0
    if not (800 <= rating <= 2000):
        continue
    sol = r["solutions"]; bad = r["incorrect_solutions"]
    good = [(l, s) for l, s in zip(sol["language"], sol["solution"]) if l in EXT]
    wr = [(l, s) for l, s in zip(bad["language"], bad["solution"]) if l in EXT and len(s) < 12000]
    if not good or len(wr) < 5:
        continue
    cands.append((r, good, wr))
print("candidates:", len(cands))
rnd = random.Random(2026)
pick = rnd.sample(cands, 12)
out.mkdir(parents=True, exist_ok=True)
for i, (r, good, wr) in enumerate(pick, 1):
    d = out / str(i)
    d.mkdir(exist_ok=True)
    # A regenerated solution may switch language. Clear only prior generated source paths.
    for slot in ["correct", *map(str, range(1, 6))]:
        for ext in EXT.values():
            (d / f"{i}-{slot}.{ext}").unlink(missing_ok=True)
    tl = (r["time_limit"] or {}).get("seconds") or 2
    ml = (r["memory_limit_bytes"] or 256 * 2**20) // 2**20
    open(f"{d}/statement.md", "w").write(f"Time limit: {tl} seconds\nMemory limit: {ml} megabytes\n\n# {r['name']}\n\n{r['description']}\n")
    gl, gs = sorted(good, key=lambda x: x[0] != 2)[0]           # prefer C++ author (fast oracle)
    open(f"{d}/{i}-correct.{EXT[gl]}", "w").write(gs)
    for j, (l, s) in enumerate(rnd.sample(wr, 5), 1):
        open(f"{d}/{i}-{j}.{EXT[l]}", "w").write(s)
    print(i, "rating", r["cf_rating"], "tl", tl, "langs", [EXT[l] for l, _ in rnd.sample(wr, 0)] or "", "author", EXT[gl])
