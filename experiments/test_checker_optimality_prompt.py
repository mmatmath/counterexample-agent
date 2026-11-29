"""Checker prompt with an explicit optimality requirement: do fresh Qwen checkers for task 3 reject the
non-optimal 3-3 answer (112 presses vs 35)? 3 independent generations, each judged on the same input."""
import argparse, glob, os, pathlib, shutil, subprocess, sys, tempfile
sys.path.insert(0, os.path.expanduser("~/hack/hackbot"))
os.chdir(os.path.expanduser("~/hack"))
p = pathlib.Path.home() / "hack/hackbot/hb/prompts.py"
s = p.read_text()
old = "Validate the contestant output fully: format, ranges, that the construction really satisfies the statement, and its value vs the jury value."
if old in s:
    s = s.replace(old, old + "\nIf the problem asks for an OPTIMAL answer (minimum / maximum / smallest number of ...), you MUST compute the value of the\n"
                  "contestant's answer from the construction itself (count, sum, length ...) and REJECT it if it is worse than the jury's\n"
                  "value: a correct-looking but non-optimal answer is WRONG.")
    p.write_text(s); print("prompt updated")
import run as R
from hb.llm import LLM
from hb.log import Log
from hb.tasks import discover
H = os.path.expanduser("~/hack")
d = tempfile.mkdtemp()
subprocess.run(["g++", "-O2", "-o", f"{d}/a", f"{H}/problems/3/3-correct.cpp"], check=True)
subprocess.run(["g++", "-O2", "-o", f"{d}/w", glob.glob(f"{H}/problems/3/3-3.cpp")[0]], check=True)
inp = open(glob.glob(f"{H}/runs/qwen50/outR3/hacks/3-3.in")[0], "rb").read()
open(f"{d}/in", "wb").write(inp)
open(f"{d}/ans", "wb").write(subprocess.run([f"{d}/a"], input=inp, capture_output=True).stdout)
open(f"{d}/o", "wb").write(subprocess.run([f"{d}/w"], input=inp, capture_output=True).stdout)
task = {t.id: t for t in discover("problems")}["3"]
for trial in range(3):
    work = f"runs/chk_test/w{trial}"
    shutil.rmtree(work, ignore_errors=True); os.makedirs(f"{work}/task_3")
    for f in ("spec.json", "validator.py"):
        shutil.copy(f"/mnt/c/hbtest/run/work/task_3/{f}", f"{work}/task_3/{f}")
    shutil.copy(f"{H}/runs/roles2/work/task_3/gen.py", f"{work}/task_3/gen.py")
    ns = argparse.Namespace(tasks="problems", only="3", no_llm=False, workers=4, stress_seconds=None, max_seconds=None,
                            llm_rounds=None, roles=None, token_budget=None, work_dir=work, out_dir=f"{work}/out", cmd=None,
                            dry=False, min_ratio=0.25)
    cfg = R.build_cfg(ns)
    cfg.llm_seed = trial
    llm = LLM(cfg, Log(f"{work}/log.jsonl"))
    llm.cache_dir = f"{work}/llm_cache"; os.makedirs(llm.cache_dir, exist_ok=True)
    h = R.setup_task(cfg, llm, Log(f"{work}/log.jsonl"), task)
    chk = f"{work}/task_3/checker.py"
    if not os.path.exists(chk):
        print(trial, "no checker"); continue
    r = subprocess.run([sys.executable, chk, f"{d}/in", f"{d}/o", f"{d}/ans"], capture_output=True)
    print(f"trial {trial}: checker {'REJECTS' if r.returncode else 'ACCEPTS'} the non-optimal 3-3 answer; {r.stderr.decode()[-120:]!r}")
