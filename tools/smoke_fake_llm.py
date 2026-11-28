"""Smoke test of every LLM-facing code path with a FAKE model that returns real Qwen outputs from earlier runs.
Checks: generator ensemble, checker probes + consensus (lax checker rejected), probe with the trace tool,
per-solution token budget. Run: python3 smoke_fake_llm.py"""
import os, shutil, sys, tempfile
sys.path.insert(0, os.path.expanduser("~/hack/hackbot"))
os.chdir(os.path.expanduser("~/hack"))
import run as R
from hb.log import Log
from hb.roles import Roles
from hb.tasks import discover

H = os.path.expanduser("~/hack/runs")
code = lambda p: open(p).read()


class FakeLLM:
    def __init__(self, answers):
        self.answers, self.calls, self.by_key = answers, [], {}
        self.tokens_in = self.tokens_out = 0

    @property
    def tokens(self):
        return self.tokens_in + self.tokens_out

    def used(self, key):
        return self.by_key.get(key, 0)

    def chat(self, messages, temperature=0.7, sample=0, max_tokens=None, tag=""):
        kind = tag.split(":")[-1]
        self.calls.append(tag)
        k = tag.split(":")[0]
        self.by_key[k] = self.by_key.get(k, 0) + 1000
        opts = self.answers.get(kind, ["no idea"])
        return opts[(sample % 10) % len(opts)]


fence = lambda c: "Plan...\n```python\n" + c + "\n```"
work = tempfile.mkdtemp(prefix="smoke_")
out = tempfile.mkdtemp(prefix="smoke_out_")
cfg = R.build_cfg(R.argparse.Namespace(tasks="problems", only="", no_llm=False, workers=4, stress_seconds=5,
                                       max_seconds=3, llm_rounds=1, roles=None, token_budget=None, work_dir=work,
                                       out_dir=out, cmd=None, dry=False, min_ratio=0.25))
log = Log(os.path.join(out, "log.jsonl"))
tasks = {t.id: t for t in discover("problems")}
ok = True

# ---- task 3: lax checker (qwen50) first, strict (baseline_llm) second -> only the strict one may be accepted
for t, gens, chks in (("3", ["baseline_llm", "qwen50"], ["qwen50", "baseline_llm"]),
                      ("7", ["baseline_llm", "qwen50"], ["baseline_llm", "qwen50"])):
    os.makedirs(f"{work}/task_{t}")
    for f in ("spec.json", "validator.py"):
        shutil.copy(f"{H}/qwen50/work/task_{t}/{f}", f"{work}/task_{t}/{f}")
    llm = FakeLLM({"gen": [fence(code(f"{H}/{r}/work/task_{t}/gen.py")) for r in gens],
                   "checker": [fence(code(f"{H}/{r}/work/task_{t}/checker.py")) for r in chks]})
    h = R.setup_task(cfg, llm, log, tasks[t])
    files = sorted(os.listdir(f"{work}/task_{t}"))
    ens = os.path.exists(f"{work}/task_{t}/gen_1.py")
    chk = code(f"{work}/task_{t}/checker.py")
    print(f"task {t}: files={files}\n   gen ensemble={ens}  extra checkers={len(h.judge.extra_checkers)}  calls={llm.calls}")
    if t == "3":
        good = chk.strip() == code(f"{H}/baseline_llm/work/task_3/checker.py").strip()
        print("   kept checker equals lax qwen50 one:", chk.strip() == code(f"{H}/qwen50/work/task_3/checker.py").strip())
        print("   lax checker rejected, strict one kept:", good); ok &= good
    if t == "7":
        print("   consensus of 2 checkers:", len(h.judge.extra_checkers) == 1); ok &= len(h.judge.extra_checkers) == 1
    ok &= ens
    # cheap stress with the ensemble + consensus: must still find WA hacks
    h.stress(h.gen, ("tiny", "small", "edge"), 15, "stress_small")
    print(f"   hacked after 15 s stress: {sorted(set(h.judge.wrongs) - h.alive)}")

# ---- probe with the trace tool on a Python wrong solution (1-5), and the per-solution budget
t = "1"
os.makedirs(f"{work}/task_{t}")
for f in ("spec.json", "validator.py", "gen.py"):
    shutil.copy(f"{H}/qwen50/work/task_{t}/{f}", f"{work}/task_{t}/{f}")
probe_answer = ("Line 6 condition looks suspicious.\n```trace\n7 a, K2\n89 20 41 1 11\n```\n"
                "```input\n89 20 41 1 11\n```\n")
llm = FakeLLM({"probe": [probe_answer]})
h = R.setup_task(cfg, llm, log, tasks[t])
Rl = Roles(h)
Rl.probe("5", steps=2)
plog = getattr(Rl, "last_probe_log", [])
print("probe log:", plog)
tr = [e for e in plog if e.startswith("- trace")]
ok &= bool(tr) and "a=" in tr[0] and not any("input ''" in e for e in plog)
# per-solution budget: with a tiny budget the LLM roles must be skipped
used = llm.used("1-5")
print("budget used for 1-5:", used, "| budget check would skip roles:", used >= 1500)
ok &= used == 2000
print("SMOKE", "OK" if ok else "FAILED")
