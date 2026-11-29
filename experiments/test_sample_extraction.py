import glob, json, os, subprocess, sys, tempfile
sys.path.insert(0, os.path.expanduser("~/hack/hackbot"))
from hb.prepare import regex_samples
from hb.compare import same_answer
H = os.path.expanduser("~/hack")
tmp = tempfile.mkdtemp()


def author(t):
    a = glob.glob(f"{H}/bench200/{t}/{t}-correct.*")[0]
    if a.endswith(".py"):
        return ["python3", a]
    subprocess.run(["g++", "-O2", "-o", f"{tmp}/{t}", a], capture_output=True)
    return [f"{tmp}/{t}"]


def score(samples, cmd):
    ok = 0
    for s in samples:
        try:
            r = subprocess.run(cmd, input=s["input"].encode(), capture_output=True, timeout=10)
            ok += r.returncode == 0 and same_answer(s["output"].encode(), r.stdout)
        except subprocess.TimeoutExpired:
            pass
    return ok


tot = {"new_tasks": 0, "new_s": 0, "new_ok": 0, "llm_tasks": 0, "llm_s": 0, "llm_ok": 0, "new_allbad": 0, "llm_allbad": 0}
for t in range(1, 101):
    st = open(f"{H}/bench200/{t}/statement.md").read()
    cmd = author(t)
    new = regex_samples(st)
    if new:
        k = score(new, cmd); tot["new_tasks"] += 1; tot["new_s"] += len(new); tot["new_ok"] += k; tot["new_allbad"] += k == 0
    sp = f"{H}/runs/b200_1/work/task_{t}/spec.json"
    if os.path.exists(sp):
        old = [s for s in json.load(open(sp)).get("samples", []) if s.get("input") and s.get("output")]
        if old:
            k = score(old, cmd); tot["llm_tasks"] += 1; tot["llm_s"] += len(old); tot["llm_ok"] += k; tot["llm_allbad"] += k == 0
print(f"new plain-text parser: {tot['new_tasks']} tasks with samples, author reproduces {tot['new_ok']}/{tot['new_s']} samples, "
      f"tasks where ALL samples fail: {tot['new_allbad']}")
print(f"LLM-extracted (run b200_1): {tot['llm_tasks']} tasks, author reproduces {tot['llm_ok']}/{tot['llm_s']}, "
      f"tasks where ALL samples fail: {tot['llm_allbad']}")
# contest tasks: fenced format must be unchanged
for t in range(1, 11):
    s = regex_samples(open(f"{H}/problems/{t}/statement.md").read())
    print(f"contest {t}: {len(s)} samples", end="; ")
print()
