"""Build an ensemble work dir from generators Qwen wrote in earlier runs (simulates HB_GEN_ENSEMBLE=3 in one run).
Validator/spec: from the latest run that has them (qwen50, else roles2). Checker: the one with the best probe score.
Generators: up to 3 DISTINCT ones, in run order baseline_llm, qwen50, roles2 (then others)."""
import hashlib, json, os, shutil, subprocess, sys, tempfile
sys.path.insert(0, os.path.expanduser("~/hack/hackbot"))
from hb.prepare import ensemble_dispatcher, perturbed_outputs
H = os.path.expanduser("~/hack")
RUNS = ["baseline_llm", "qwen50", "roles2", "llm1", "llm2", "roles1", "raw1"]
out = f"{H}/runs/ens/work"
shutil.rmtree(f"{H}/runs/ens", ignore_errors=True)
for t in range(1, 11):
    d = f"{out}/task_{t}"; os.makedirs(d)
    src = next(r for r in ("qwen50", "roles2") if os.path.exists(f"{H}/runs/{r}/work/task_{t}/validator.py"))
    for f in ("spec.json", "validator.py"):
        shutil.copy(f"{H}/runs/{src}/work/task_{t}/{f}", d)
    gens, seen = [], set()
    for r in RUNS:
        g = f"{H}/runs/{r}/work/task_{t}/gen.py"
        if os.path.exists(g):
            code = open(g).read()
            if "GENS = " in code:      # already a dispatcher
                continue
            h = hashlib.sha1(code.encode()).hexdigest()
            if h not in seen and len(gens) < 3:
                seen.add(h); gens.append((r, code))
    paths = []
    for i, (r, code) in enumerate(gens):
        p = f"{d}/gen_{i}.py"; open(p, "w").write(code); paths.append(p)
    open(f"{d}/gen.py", "w").write(ensemble_dispatcher(paths) if len(paths) > 1 else gens[0][1])
    # checker: best probe score among runs' checkers (same rule as the final code: >= 0.75)
    chk = []
    for r in RUNS:
        c = f"{H}/runs/{r}/work/task_{t}/checker.py"
        if os.path.exists(c):
            chk.append((r, c))
    picked = None
    if chk:
        tmp = tempfile.mkdtemp()
        srcf = [f for f in os.listdir(f"{H}/problems/{t}") if f.startswith(f"{t}-correct")][0]
        if srcf.endswith(".cpp"):
            subprocess.run(["g++", "-O2", "-o", f"{tmp}/a", f"{H}/problems/{t}/{srcf}"], check=True); cmd = [f"{tmp}/a"]
        else:
            cmd = [sys.executable, f"{H}/problems/{t}/{srcf}"]
        tests = [subprocess.run([sys.executable, f"{d}/gen.py", str(s), "small"], capture_output=True).stdout for s in range(6)]
        best = (-1, None)
        for r, c in chk:
            pr = rej = 0
            for x in tests:
                a = subprocess.run(cmd, input=x, capture_output=True).stdout
                open(f"{tmp}/in", "wb").write(x); open(f"{tmp}/ans", "wb").write(a)
                if subprocess.run([sys.executable, c, f"{tmp}/in", f"{tmp}/ans", f"{tmp}/ans"], capture_output=True).returncode:
                    pr = -999; break   # rejects the author: unusable
                for _, o in perturbed_outputs(a):
                    open(f"{tmp}/p", "wb").write(o); pr += 1
                    rej += subprocess.run([sys.executable, c, f"{tmp}/in", f"{tmp}/p", f"{tmp}/ans"], capture_output=True).returncode != 0
            sc = rej / pr if pr > 0 else -1
            if sc > best[0]:
                best = (sc, (r, c))
        if best[1]:
            shutil.copy(best[1][1], f"{d}/checker.py"); picked = (best[1][0], round(best[0], 2))
    print(f"task {t}: validator from {src}; gens {[r for r, _ in gens]}; checker {picked}")
