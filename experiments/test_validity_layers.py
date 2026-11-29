"""Validity layers measured on real bench200 hacks labelled by the hidden judges (same Qwen model through AITunnel,
the contest quota is not touched). Tasks: every task with an INVALID hack in runs b200_1 (1-100) and fresh50
(101-150); all hacks of those tasks are re-checked.
  V1  validator regenerated with the current prompt (statement guarantees as a mandatory checklist)
  V2  V1 prompt + guarantee-violation probes (HB_GUARANTEE_PROBES=1)
  V3  V1 + an independent second validator (consensus: both must accept)
The original validators accepted every one of these hacks (baseline: 0 caught, 0 lost).
Reports, per variant: invalid hacks rejected (caught) and valid hacks rejected (lost)."""
import glob, json, os, shutil, sys
from concurrent.futures import ThreadPoolExecutor
H = os.path.expanduser("~/hack")
os.environ.update(HB_KEY=open(f"{H}/.secrets/aitunnel.key").read().strip(), HB_API_BASE="https://api.aitunnel.ru",
                  HB_MODEL="qwen3-coder-next", HB_LLM_PARALLEL="6")
sys.path.insert(0, f"{H}/hackbot")
os.chdir(H)
import argparse
import run as R
from hb.execute import run, compile_program
from hb.llm import LLM
from hb.log import Log
from hb.prepare import Prep
from hb.tasks import discover, read_text

OUT = f"{H}/runs/validity2"
shutil.rmtree(OUT, ignore_errors=True)
os.makedirs(OUT)
labels, files, srcrun = {}, {}, {}
for rn in ("b200_1", "fresh50"):
    for ev in glob.glob(f"runs/{rn}/out*/bench_eval.json"):
        for k, v in json.load(open(ev))["per_target"].items():
            if v.startswith("CONFIRMED") or v.startswith("INVALID"):
                labels[k] = "valid" if v.startswith("CONFIRMED") else "invalid"
                srcrun[k.rsplit("-", 1)[0]] = rn
    for f in glob.glob(f"runs/{rn}/out*/hacks/*.in"):
        files.setdefault(os.path.basename(f)[:-3], f)
tasks_bad = sorted({k.rsplit("-", 1)[0] for k, v in labels.items() if v == "invalid" and k in files}, key=int)
print("tasks with invalid hacks:", tasks_bad, flush=True)
TASKS = {t.id: t for t in discover("bench200")}
ns = argparse.Namespace(tasks="bench200", only=None, no_llm=False, workers=4, stress_seconds=None, max_seconds=None,
                        llm_rounds=None, roles=None, token_budget=None, work_dir=f"{OUT}/work", out_dir=f"{OUT}/out",
                        cmd=None, dry=False, min_ratio=0.25)
cfg = R.build_cfg(ns)
log = Log(f"{OUT}/log.jsonl")
llm = LLM(cfg, log)


def prep_for(t, variant):
    src = f"runs/{srcrun[t]}/work/task_{t}"
    wdir = f"{OUT}/{variant}/task_{t}"
    os.makedirs(wdir, exist_ok=True)
    shutil.copy(f"{src}/spec.json", f"{wdir}/spec.json")
    task = TASKS[t]
    p = Prep(cfg, llm, log, task, read_text(task.statement), wdir)
    p.spec = p.get_spec()
    return p


def one(t):
    hacks = [(k, files[k], labels[k]) for k in labels if k.rsplit("-", 1)[0] == t and k in files]
    res = {}
    try:
        os.environ["HB_GUARANTEE_PROBES"] = "0"
        p1 = prep_for(t, "V1")
        v1 = p1.get_validator()
        v1b = p1.get_validator(name="validator_2.py", offset=5)
        p2 = prep_for(t, "V2")
        p2.guarantee_violations()          # computed once with the flag semantics below
        neg = list(p2._gviol)
        # V2 = the V1 procedure with the violations added as negative probes
        os.environ["HB_GUARANTEE_PROBES"] = "1"
        v2 = p2.get_validator()
        os.environ["HB_GUARANTEE_PROBES"] = "0"
    except Exception as e:
        print(t, "ERROR", repr(e), flush=True)
        return t, {}
    for k, f, lab in hacks:
        inp = open(f, "rb").read()
        acc = lambda v: v is not None and run(v, inp, tl=10, ml_mb=2048, stack_mb=512).ok
        a1, a1b, a2 = acc(v1), acc(v1b), acc(v2)
        res[k] = dict(label=lab, V1=not a1, V2=not a2, V3=not (a1 and a1b))
    print(t, "hacks", len(hacks), "violations", len(neg), {k: v for k, v in res.items() if v["label"] == "invalid"},
          flush=True)
    return t, res


allres = {}
with ThreadPoolExecutor(4) as ex:
    for t, r in ex.map(one, tasks_bad):
        allres.update(r)
json.dump(allres, open(f"{OUT}/results.json", "w"), indent=1)
inv = [v for v in allres.values() if v["label"] == "invalid"]
val = [v for v in allres.values() if v["label"] == "valid"]
print(f"\nhacks: {len(inv)} invalid, {len(val)} valid (labels from the hidden judges)")
for var, name in (("V1", "guarantee checklist in the prompt"), ("V2", "+ guarantee-violation probes"),
                  ("V3", "+ second validator (consensus)")):
    print(f"{var} {name:36s} invalid caught {sum(v[var] for v in inv)}/{len(inv)}   "
          f"valid lost {sum(v[var] for v in val)}/{len(val)}")
print("model tokens:", llm.tokens)
