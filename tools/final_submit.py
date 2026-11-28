"""Final check submission: merge the parallel out dirs, keep only verified hacks, add the system's slowest
valid inputs (TLE candidates) for solutions without a local hack, check archive limits, submit with client.py,
wait for verdicts. usage: python3 final_submit.py DEST SRC... [--dry]"""
import json, os, shutil, sys, time
sys.path.insert(0, os.path.expanduser("~/hack/hackbot"))
from hb import server

class Log:
    def say(self, m): print(m, flush=True)
    def event(self, kind, **kw): print(kind, json.dumps(kw)[:300], flush=True)

dry = "--dry" in sys.argv
args = [a for a in sys.argv[1:] if a != "--dry"]
dest, srcs = args[0], args[1:]
os.makedirs(dest, exist_ok=True)
hacks, cands, files = {}, {}, {}
for s in srcs:
    st = os.path.join(s, "state.json")
    if not os.path.exists(st):
        continue
    d = json.load(open(st))
    for k, v in d["hacks"].items():
        f = os.path.join(s, "hacks", k + ".in")
        if k in hacks or v.get("verified") is False or not os.path.exists(f):
            continue
        hacks[k] = dict(v, src=s)
        files[k] = f
    for k, v in d.get("candidates", {}).items():
        f = os.path.join(s, "candidates", k + ".in")
        if v["strategy"].startswith("env_"):   # environment quirk the judge does not have (int-digit limit is off)
            continue
        if os.path.exists(f) and (k not in cands or v["ratio"] > cands[k]["ratio"]):
            cands[k] = dict(v, file=f, src=s)
for k, c in cands.items():
    if k not in files:
        files[k] = c["file"]
        hacks[k] = {"verdict": "TLE-candidate", "strategy": "candidate_" + c["strategy"],
                    "info": f"local {c['local_time']}s = {c['ratio']:.0%} of server threshold", "src": c["src"]}
keys = sorted(files, key=lambda k: tuple(int(x) for x in k.split("-")))
total = sum(os.path.getsize(files[k]) for k in keys)
print(f"{len(keys)} tests ({sum(not h['verdict'].startswith('TLE-c') for h in hacks.values())} local hacks + "
      f"{sum(h['verdict'].startswith('TLE-c') for h in hacks.values())} TLE candidates), {total / 2**20:.2f} MiB uncompressed")
for k in keys:
    h = hacks[k]
    print(f"  {k:6s} {h['verdict']:14s} {h['strategy']:22s} {os.path.basename(h['src'])}")
missing = [f"{t}-{s}" for t in range(1, 11) for s in range(1, 6) if f"{t}-{s}" not in files]
print("no test at all for:", missing or "none")
assert len(keys) <= 128 and total <= 20 * 2**20, "archive limits exceeded"
json.dump(hacks, open(os.path.join(dest, "final_hacks.json"), "w"), indent=1)
if dry:
    sys.exit(0)
res = server.submit_files(files, dest, Log(), label="final")
json.dump(res, open(os.path.join(dest, "final_server_results.json"), "w"), indent=1)
print("SERVER RESULTS:")
for k in keys:
    print(f"  {k:6s} {res.get(k, '?'):14s} local={hacks[k]['verdict']}")
from collections import Counter
print(Counter(res.values()))
