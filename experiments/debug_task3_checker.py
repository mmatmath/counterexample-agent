import glob, os, subprocess, sys, tempfile
H = os.path.expanduser("~/hack")
d = tempfile.mkdtemp()
subprocess.run(["g++", "-O2", "-o", f"{d}/a", f"{H}/problems/3/3-correct.cpp"], check=True)
subprocess.run(["g++", "-O2", "-o", f"{d}/w", glob.glob(f"{H}/problems/3/3-3.cpp")[0]], check=True)
new, old = "/mnt/c/hbtest/run/work/task_3/checker.py", f"{H}/runs/roles2/work/task_3/checker.py"
inp = open(glob.glob(f"{H}/runs/qwen50/outR3/hacks/3-3.in")[0], "rb").read()
a = subprocess.run([f"{d}/a"], input=inp, capture_output=True).stdout
w = subprocess.run([f"{d}/w"], input=inp, capture_output=True).stdout
open(f"{d}/in", "wb").write(inp); open(f"{d}/ans", "wb").write(a); open(f"{d}/o", "wb").write(w)
for n, c in (("new", new), ("old", old)):
    r = subprocess.run([sys.executable, c, f"{d}/in", f"{d}/o", f"{d}/ans"], capture_output=True)
    print(n, "rc", r.returncode, r.stderr.decode()[-200:])
print("input:", inp[:300])
print("author:", a[:300])
print("wrong :", w[:300])
