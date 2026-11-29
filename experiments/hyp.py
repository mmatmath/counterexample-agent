"""Hypothesis stand: run ONE search method on the unsolved pool U with an identical start state.
usage: python3 hyp.py NAME ROLES [SECONDS_PER_ROLE]
  - tools (validator / generators / checker / schema / naive) are copied from the baseline run b200_1, LLM cache NOT
    copied (every arm pays for its own model calls);
  - in every task all solutions outside U are pre-marked as hacked, the cheap phase is disabled: only the tested
    roles can break anything;
  - result: out/state.json per task; evaluated with the hidden judges (bench_eval) at the end."""
import glob, json, os, shutil, subprocess, sys, time
H = os.path.expanduser("~/hack")
os.chdir(H)
name, roles = sys.argv[1], sys.argv[2]
secs = sys.argv[3] if len(sys.argv) > 3 else "240"
man = {m["id"]: m for m in json.load(open(f"{H}/bench200_judges/manifest.json"))}
ev = json.load(open(sorted(glob.glob(f"{H}/runs/b200_1/out*/bench_eval.json"))[0]))["per_target"]
U = sorted(k for k, v in ev.items() if not v.startswith("CONFIRMED") and not man[k.rsplit("-", 1)[0]].get("multi_by_statement"))
if os.path.exists(f"{H}/runs/hyp_U.json"):   # repeated runs: the SAME pool as the first experiment
    U = json.load(open(f"{H}/runs/hyp_U.json"))
else:
    json.dump(U, open(f"{H}/runs/hyp_U.json", "w"))
tasks = sorted({k.rsplit("-", 1)[0] for k in U}, key=int)
R = f"runs/hyp_{name}"
shutil.rmtree(R, ignore_errors=True)
os.makedirs(R)
print(f"{name}: roles={roles}, HB_SEED={os.environ.get('HB_SEED', '0')}, |U|={len(U)} targets in {len(tasks)} tasks", flush=True)
procs = []
key = open(f"{H}/.secrets/aitunnel.key").read().strip()
env = dict(os.environ, HB_KEY=key, HB_API_BASE="https://api.aitunnel.ru", HB_MODEL="qwen3-coder-next",
           HB_LLM_PARALLEL="3", HB_ROLES=roles, HB_STRESS_SECONDS="0", HB_RAW_SECONDS=os.environ.get("HB_RAW_SECONDS", "0"), HB_MAX_SECONDS="0",
           HB_SMUT_SECONDS=secs, HB_TARGETED_SECONDS=str(max(10, int(secs) // 4)))
for t in tasks:
    src = f"runs/b200_1/work/task_{t}"
    dst = f"{R}/work/task_{t}"
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("build", "roles", "llm_cache"))
    for f in glob.glob(f"{dst}/*.py"):
        s = open(f).read().replace(os.path.abspath("runs/b200_1/work"), os.path.abspath(f"{R}/work"))
        open(f, "w").write(s)
    out = f"{R}/out_{t}"
    os.makedirs(f"{out}/hacks")
    targets = {k.rsplit("-", 1)[1] for k in U if k.rsplit("-", 1)[0] == t}
    others = {str(x["sol"]) for x in man[t]["targets"]} - targets
    others |= {str(s) for s in range(1, 6)} - targets
    state = {"hacks": {f"{t}-{s}": {"verdict": "PRE", "strategy": "pre-marked (not in U)", "info": "", "size": 0,
                                    "t": 0, "submitted": False} for s in others}}
    json.dump(state, open(f"{out}/state.json", "w"))
    procs.append(subprocess.Popen(
        ["/usr/bin/python3", "-I", "hackbot/run.py", "hunt", "--tasks", "bench200", "--only", t,
         "--work-dir", f"{R}/work", "--out-dir", out, "--workers", "3"],
        stdout=open(f"{R}/log_{t}.txt", "w"), stderr=subprocess.STDOUT, env=env))
t0 = time.time()
for p in procs:
    p.wait()
# hidden-judge evaluation of the NEW hacks only (pre-marked ones have no files)
res = subprocess.run(["/usr/bin/python3", "-I", "hackbot/tools/bench_eval.py", "bench200", "bench200_judges"] +
                     sorted(glob.glob(f"{R}/out_*")), capture_output=True, text=True,
                     env=dict(os.environ, BENCH_RANGE="1-100"))
per = json.load(open(sorted(glob.glob(f"{R}/out_*"))[0] + "/bench_eval.json"))["per_target"]
broken = [k for k in U if per.get(k, "").startswith("CONFIRMED")]
invalid = [k for k in U if per.get(k, "").startswith("INVALID") or per.get(k, "").startswith("NOT REPR")]
tok = 0
for f in glob.glob(f"{R}/out_*/log.jsonl"):
    for l in open(f):
        e = json.loads(l)
        if e.get("kind") == "llm":
            tok += e.get("tokens_in", 0) + e.get("tokens_out", 0)
summary = {"name": name, "roles": roles, "seed": int(os.environ.get("HB_SEED", "0")), "U": len(U), "broken": len(broken), "invalid": len(invalid),
           "broken_keys": broken, "invalid_keys": invalid, "tokens": tok, "wall_s": round(time.time() - t0)}
json.dump(summary, open(f"{R}/summary.json", "w"), indent=1)
print(json.dumps(summary))
