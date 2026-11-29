"""Probe score of task-3 and task-7 checkers from several runs with the extended probes (no model)."""
import glob, os, subprocess, sys, tempfile
sys.path.insert(0, os.path.expanduser("~/hack/hackbot"))
from hb.prepare import perturbed_outputs
H = os.path.expanduser("~/hack")
d = tempfile.mkdtemp()
for t in ("3", "7"):
    src = glob.glob(f"{H}/problems/{t}/{t}-correct.*")[0]
    if src.endswith(".cpp"):
        subprocess.run(["g++", "-O2", "-o", f"{d}/a{t}", src], check=True); cmd = [f"{d}/a{t}"]
    else:
        cmd = [sys.executable, src]
    gen = f"{H}/runs/roles2/work/task_{t}/gen.py"
    tests = [subprocess.run([sys.executable, gen, str(s), "small"], capture_output=True).stdout for s in range(8)]
    checkers = {"final run (lax?)": f"/mnt/c/hbtest/run/work/task_{t}/checker.py",
                "roles2 (strict)": f"{H}/runs/roles2/work/task_{t}/checker.py",
                "qwen50": f"{H}/runs/qwen50/work/task_{t}/checker.py"}
    for name, chk in checkers.items():
        if not os.path.exists(chk):
            continue
        probes = rej = 0
        bykind = {}
        for x in tests:
            a = subprocess.run(cmd, input=x, capture_output=True).stdout
            open(f"{d}/in", "wb").write(x); open(f"{d}/ans", "wb").write(a)
            for why, o in perturbed_outputs(a):
                open(f"{d}/p", "wb").write(o); probes += 1
                r = subprocess.run([sys.executable, chk, f"{d}/in", f"{d}/p", f"{d}/ans"], capture_output=True).returncode != 0
                rej += r
                k = bykind.setdefault(why[:30], [0, 0]); k[0] += r; k[1] += 1
        print(f"task {t} {name:18s}: {rej}/{probes} = {rej / max(probes, 1):.2f}  {bykind}")
