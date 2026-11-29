"""Merge out dirs of parallel `run.py hunt` processes, keep only re-verified hacks, add the slowest valid inputs as
TLE candidates for solutions without a local hack, check the judge's archive limits, write DEST/hacks.zip and
(unless --dry) submit it with client.py (HB_CLIENT) and print the verdicts.
usage: python3 final_submit.py DEST OUT_DIR [OUT_DIR ...] [--tasks TASKS_DIR] [--dry]"""
import json, os, sys, zipfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # repo root
from hb import server
from hb.tasks import discover


class Log:
    def say(self, m): print(m, flush=True)
    def event(self, kind, **kw): print(kind, json.dumps(kw)[:300], flush=True)


args = sys.argv[1:]
dry = "--dry" in args
args = [a for a in args if a != "--dry"]
tasks_dir = None
if "--tasks" in args:
    i = args.index("--tasks"); tasks_dir = args[i + 1]; del args[i:i + 2]
dest, srcs = args[0], args[1:]
os.makedirs(dest, exist_ok=True)
hacks, cands, files = {}, {}, {}
for s in srcs:
    st = os.path.join(s, "state.json")
    if not os.path.exists(st):
        continue
    try:
        d = json.load(open(st))
    except Exception:      # killed mid-write: fall back to the saved test files
        import glob
        d = {"hacks": {os.path.basename(f)[:-3]: {"verdict": "?", "strategy": "recovered"}
                       for f in glob.glob(os.path.join(s, "hacks", "*.in"))}, "candidates": {}}
    for k, v in d["hacks"].items():
        f = os.path.join(s, "hacks", k + ".in")
        if k in hacks or v.get("verified") is False or not os.path.exists(f):
            continue
        hacks[k] = dict(v, src=s)
        files[k] = f
    for k, v in d.get("candidates", {}).items():
        if v["strategy"].startswith("env_"):   # environment quirks are not submitted by default
            continue
        f = os.path.join(s, "candidates", k + ".in")
        r = v.get("median_ratio", v["ratio"])   # re-measured median (run.py verify) when available
        if os.path.exists(f) and (k not in cands or r > cands[k].get("median_ratio", cands[k]["ratio"])):
            cands[k] = dict(v, file=f, src=s)
for k, c in cands.items():
    if k not in files:
        files[k] = c["file"]
        hacks[k] = {"verdict": "TLE-candidate", "strategy": "candidate_" + c["strategy"],
                    "info": (f"local median {c['median_time']}s = {c['median_ratio']:.0%} of the TLE threshold"
                             + ("" if c.get("input_dependent") is not False else ", slowness does not depend on the input")
                             if "median_ratio" in c else f"local {c['local_time']}s = {c['ratio']:.0%} of the TLE threshold"),
                    "src": c["src"]}


def order(k):
    t, s = k.rsplit("-", 1)
    return (int(t) if t.isdigit() else 10**9, t, int(s) if s.isdigit() else s)


keys = sorted(files, key=order)
total = sum(os.path.getsize(files[k]) for k in keys)
n_tle = sum(h["verdict"] == "TLE-candidate" for h in hacks.values())
print(f"{len(keys)} tests ({len(keys) - n_tle} verified local hacks + {n_tle} TLE candidates), "
      f"{total / 2**20:.2f} MiB uncompressed")
for k in keys:
    h = hacks[k]
    print(f"  {k:8s} {h['verdict']:14s} {h['strategy']:24s}")
if tasks_dir:
    expected = [f"{t.id}-{s}" for t in discover(tasks_dir) for s in sorted(t.wrong)]
    missing = [k for k in expected if k not in files]
    print(f"solutions with a test: {len(expected) - len(missing)}/{len(expected)}; no test for: {missing or 'none'}")
if len(keys) > 128 or total > 20 * 2**20:
    print("WARNING: archive exceeds the judge limits (128 files / 20 MiB): biggest tests are dropped")
    keys = sorted(keys, key=lambda k: os.path.getsize(files[k]))
    while len(keys) > 128 or sum(os.path.getsize(files[k]) for k in keys) > 20 * 2**20:
        keys.pop()
with zipfile.ZipFile(os.path.join(dest, "hacks.zip"), "w", zipfile.ZIP_DEFLATED) as z:
    for k in keys:
        z.write(files[k], arcname=k + ".in")   # flat archive, <task>-<solution>.in
json.dump(hacks, open(os.path.join(dest, "final_hacks.json"), "w"), indent=1)
print("ZIP:", os.path.join(dest, "hacks.zip"))
if dry:
    sys.exit(0)
res = server.submit_files({k: files[k] for k in keys}, dest, Log(), label="final")
json.dump(res, open(os.path.join(dest, "final_server_results.json"), "w"), indent=1)
print("SERVER RESULTS (for problems already hacked by the team the status API reports the team status):")
for k in keys:
    print(f"  {k:8s} {res.get(k, '?'):14s} local={hacks[k]['verdict']}")
