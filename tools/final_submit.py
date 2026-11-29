"""Build DEST/hacks.zip from locally confirmed results and speculative TLE candidates.
Unless --dry, submit it through client.py (HB_CLIENT) and print the team's reported statuses.
Usage: python3 final_submit.py DEST OUT_DIR [OUT_DIR ...] [--tasks TASKS_DIR] [--dry]
"""
from contextlib import contextmanager
import json
import math
import os
import sys
import tempfile
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from hb import server
from hb.tasks import discover


class Log:
    def say(self, m): print(m, flush=True)
    def event(self, kind, **kw): print(kind, json.dumps(kw)[:300], flush=True)


@contextmanager
def atomic_output(path, mode, **options):
    """Publish a complete snapshot with one rename on the destination filesystem."""
    tmp = tempfile.NamedTemporaryFile(mode=mode, dir=os.path.dirname(path),
                                      prefix="." + os.path.basename(path) + ".", suffix=".tmp",
                                      delete=False, **options)
    try:
        with tmp:
            yield tmp
        os.replace(tmp.name, path)
    finally:
        try:
            os.unlink(tmp.name)
        except FileNotFoundError:
            pass


def input_file(src, slot, key, entry):
    if not isinstance(entry, dict) or "/" in key or "\\" in key or "\x00" in key:
        return None
    task, sep, sol = key.rpartition("-")
    if not task or not sep or not sol:
        return None
    path = os.path.join(src, slot, key + ".in")
    size = entry.get("size")
    if type(size) is not int or size <= 0 or not os.path.isfile(path) or os.path.getsize(path) != size:
        return None
    return path


def finite_nonnegative(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


args = sys.argv[1:]
dry = "--dry" in args
args = [a for a in args if a != "--dry"]
tasks_dir = None
if "--tasks" in args:
    i = args.index("--tasks"); tasks_dir = args[i + 1]; del args[i:i + 2]
dest, srcs = args[0], args[1:]
os.makedirs(dest, exist_ok=True)
expected = ([f"{t.id}-{s}" for t in discover(tasks_dir) for s in sorted(t.wrong)]
            if tasks_dir is not None else None)
expected_keys = set(expected) if expected is not None else None
hacks, cands, files = {}, {}, {}
for s in srcs:
    st = os.path.join(s, "state.json")
    try:
        with open(st, encoding="utf-8") as f:
            d = json.load(f)
        if not isinstance(d, dict) or not isinstance(d.get("hacks"), dict) or not isinstance(d.get("candidates", {}), dict):
            raise ValueError("invalid state format")
    except FileNotFoundError:
        continue
    except (OSError, ValueError) as exc:
        print(f"Skipped unreadable state {st}: {exc}", file=sys.stderr)
        continue
    for k, v in d["hacks"].items():
        if expected_keys is not None and k not in expected_keys:
            continue
        f = input_file(s, "hacks", k, v)
        if (not f or not isinstance(v.get("strategy"), str) or not v["strategy"]
                or not isinstance(v.get("info"), str) or not v["info"]
                or v.get("verdict") not in ("WA", "RE", "MLE", "TLE")):
            continue
        if "verified" in v and v["verified"] is not True:
            continue
        if k in hacks and (hacks[k].get("verified") is True or "verified" not in v):
            continue
        confirmation = "reverified" if v.get("verified") is True else "initial"
        hacks[k] = dict(v, src=s, confirmation=confirmation)
        files[k] = f
    for k, v in d.get("candidates", {}).items():
        if expected_keys is not None and k not in expected_keys:
            continue
        f = input_file(s, "candidates", k, v)
        if (not f or not isinstance(v.get("strategy"), str) or not v["strategy"]
                or v["strategy"].startswith("env_") or not finite_nonnegative(v.get("ratio"))
                or not finite_nonnegative(v.get("local_time"))):
            continue
        if k not in cands or v["ratio"] > cands[k]["ratio"]:
            cands[k] = dict(v, file=f, src=s)
for k, c in cands.items():
    if k not in files:
        files[k] = c["file"]
        hacks[k] = {"verdict": "TLE-candidate", "strategy": "candidate_" + c["strategy"],
                    "info": f"local {c['local_time']}s = {c['ratio']:.0%} of the TLE threshold",
                    "src": c["src"], "confirmation": "candidate"}


def order(k):
    t, s = k.rsplit("-", 1)
    return (int(t) if t.isdigit() else 10**9, t, not s.isdigit(), int(s) if s.isdigit() else s)


keys = sorted(files, key=order)
sizes = {k: os.path.getsize(files[k]) for k in keys}
total = sum(sizes.values())
if len(keys) > 128 or total > 20 * 2**20:
    keys.sort(key=sizes.get)
    dropped = []
    while len(keys) > 128 or total > 20 * 2**20:
        k = keys.pop()
        total -= sizes[k]
        dropped.append(k)
    print(f"Dropped {len(dropped)} tests to fit the judge limits (128 files / 20 MiB): {', '.join(dropped)}")
    keys.sort(key=order)
n_reverified = sum(hacks[k]["confirmation"] == "reverified" for k in keys)
n_initial = sum(hacks[k]["confirmation"] == "initial" for k in keys)
n_candidates = len(keys) - n_reverified - n_initial
print(f"{len(keys)} tests ({n_reverified} re-verified + {n_initial} initially confirmed + {n_candidates} TLE candidates), "
      f"{total / 2**20:.2f} MiB uncompressed")
for k in keys:
    h = hacks[k]
    print(f"  {k:8s} {h['verdict']:14s} {h['strategy']:24s} {h['confirmation']}")
if expected is not None:
    missing = [k for k in expected if k not in keys]
    print(f"solutions with a test: {len(expected) - len(missing)}/{len(expected)}; no test for: {missing or 'none'}")
# Finish serializing the manifest before replacing an existing archive.
with atomic_output(os.path.join(dest, "final_hacks.json"), "w", encoding="utf-8") as manifest:
    json.dump({k: hacks[k] for k in keys}, manifest, indent=1)
    manifest.flush()
    with atomic_output(os.path.join(dest, "hacks.zip"), "w+b") as f:
        with zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED) as z:
            for k in keys:
                z.write(files[k], arcname=k + ".in")
print("ZIP:", os.path.join(dest, "hacks.zip"))
if dry:
    sys.exit(0)
res = server.submit_files({k: files[k] for k in keys}, dest, Log(), label="final")
with atomic_output(os.path.join(dest, "final_server_results.json"), "w", encoding="utf-8") as f:
    json.dump(res, f, indent=1)
print("SERVER RESULTS (the status API includes earlier team successes; HACKED alone cannot identify which submission succeeded):")
for k in keys:
    print(f"  {k:8s} {res.get(k, '?'):14s} local={hacks[k]['verdict']}")
