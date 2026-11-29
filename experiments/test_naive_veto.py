"""Naive-solution veto on bench200 hacks: invalid ones caught vs valid ones lost (labels from the hidden judges)."""
import argparse, glob, json, os, shutil, sys
sys.path.insert(0, os.path.expanduser("~/hack/hackbot"))
os.chdir(os.path.expanduser("~/hack"))
import run as R
from hb.llm import LLM
from hb.log import Log
from hb.tasks import discover

TASKS = ["12", "31", "60", "63", "1", "3", "5", "7", "9", "11"]
work = "runs/naive_test/work"
shutil.rmtree("runs/naive_test", ignore_errors=True)
os.makedirs(work)
for t in TASKS:
    shutil.copytree(f"runs/b200_1/work/task_{t}", f"{work}/task_{t}", ignore=shutil.ignore_patterns("build", "roles"))
    for f in glob.glob(f"{work}/task_{t}/*.py"):   # ensemble dispatchers hold absolute paths of the old work dir
        s = open(f).read().replace(os.path.abspath("runs/b200_1/work"), os.path.abspath(work))
        open(f, "w").write(s)
ns = argparse.Namespace(tasks="bench200", only=",".join(TASKS), no_llm=False, workers=4, stress_seconds=None,
                        max_seconds=None, llm_rounds=None, roles=None, token_budget=None, work_dir=work,
                        out_dir="runs/naive_test/out", cmd=None, dry=False, min_ratio=0.25)
cfg = R.build_cfg(ns)
log = Log("runs/naive_test/log.jsonl")
llm = LLM(cfg, log)
ev = json.load(open(sorted(glob.glob("runs/b200_1/out*/bench_eval.json"))[0]))["per_target"]
hack_files = {os.path.basename(f)[:-3]: f for f in glob.glob("runs/b200_1/out*/hacks/*.in")}
tasks = {t.id: t for t in discover("bench200")}
stats = {"invalid_caught": 0, "invalid_missed": 0, "valid_kept": 0, "valid_lost": 0, "no_naive": 0}
for t in TASKS:
    h = R.setup_task(cfg, llm, log, tasks[t])
    if h is None:
        continue
    has = h.judge.naive is not None
    for k, label in ev.items():
        if k.rsplit("-", 1)[0] != t or k not in hack_files:
            continue
        sol = k.rsplit("-", 1)[1]
        v, why = h.judge.confirm(sol, open(hack_files[k], "rb").read())
        invalid = label.startswith("INVALID")
        vetoed = v is None and "naive" in why
        if not has:
            stats["no_naive"] += 1
        elif invalid:
            stats["invalid_caught" if v is None else "invalid_missed"] += 1
        elif label.startswith("CONFIRMED"):
            stats["valid_lost" if vetoed else "valid_kept"] += 1
        print(f"  {k}: judges={label[:20]:20s} naive={'yes' if has else 'no '} confirm={v} {why[:70] if v is None else ''}")
print(stats, "llm tokens:", llm.tokens)
