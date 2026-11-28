"""How often do two independent Qwen checkers (both pass all probes) disagree on outputs of the wrong solutions?
Each disagreement = a WA that one checker alone would report and the other would not (potential false WA)."""
import glob, os, subprocess, sys, tempfile, collections
H = os.path.expanduser("~/hack")
t = "7"
C1 = f"{H}/runs/baseline_llm/work/task_{t}/checker.py"
C2 = f"{H}/runs/qwen50/work/task_{t}/checker.py"
d = tempfile.mkdtemp()
author = [sys.executable, f"{H}/problems/{t}/{t}-correct.py"]
wr = {}
for s in range(1, 6):
    f = glob.glob(f"{H}/problems/{t}/{t}-{s}.*")[0]
    if f.endswith(".cpp"):
        subprocess.run(["g++", "-O2", "-o", f"{d}/w{s}", f], check=True); wr[s] = [f"{d}/w{s}"]
    else:
        wr[s] = [sys.executable, f]
tests = []
for g in (f"{H}/runs/baseline_llm/work/task_{t}/gen.py", f"{H}/runs/qwen50/work/task_{t}/gen.py"):
    for seed in range(60):
        r = subprocess.run([sys.executable, g, str(seed), ("tiny", "small", "edge")[seed % 3]], capture_output=True, timeout=20)
        if r.returncode == 0 and r.stdout.strip():
            tests.append(r.stdout)
tests += [open(f, "rb").read() for f in glob.glob(f"{H}/runs/*/out*/hacks/{t}-*.in")]
cnt = collections.Counter()
for x in tests:
    a = subprocess.run(author, input=x, capture_output=True, timeout=20)
    if a.returncode:
        continue
    open(f"{d}/in", "wb").write(x); open(f"{d}/ans", "wb").write(a.stdout)
    for s, cmd in wr.items():
        w = subprocess.run(cmd, input=x, capture_output=True, timeout=20)
        if w.returncode:
            continue
        open(f"{d}/out", "wb").write(w.stdout)
        v1 = subprocess.run([sys.executable, C1, f"{d}/in", f"{d}/out", f"{d}/ans"], capture_output=True).returncode == 0
        v2 = subprocess.run([sys.executable, C2, f"{d}/in", f"{d}/out", f"{d}/ans"], capture_output=True).returncode == 0
        cnt[("both accept" if v1 and v2 else "both reject" if not v1 and not v2 else "DISAGREE")] += 1
print(f"task {t}: {len(tests)} inputs x 5 wrong solutions:", dict(cnt))
