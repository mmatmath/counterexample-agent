"""Does the output-shape check reject the invalid hacks and keep every confirmed one?
Runs the author on every local hack of the slice baseline and the 10-task run, with sample shapes from spec.json."""
import glob, json, os, subprocess, sys, tempfile
sys.path.insert(0, os.path.expanduser("~/hack/hackbot"))
from hb.judge import token_shape, output_shapes
H = os.path.expanduser("~/hack")
ev = json.load(open(f"{H}/runs/slice_base/out0/bench_eval.json"))["per_target"]
tmp = tempfile.mkdtemp()


def author_cmd(path, tag):
    if path.endswith(".py"):
        return ["python3", path]
    subprocess.run(["g++", "-O2", "-o", f"{tmp}/{tag}", path], capture_output=True)
    return [f"{tmp}/{tag}"]


def check(tasks_dir, work, outs, evals=None):
    rej_ok = rej_bad = keep_bad = keep_ok = 0
    for st_path in glob.glob(f"{outs}/state.json"):
        out_dir = os.path.dirname(st_path)
        for k in json.load(open(st_path))["hacks"]:
            t = k.rsplit("-", 1)[0]
            spec = f"{work}/task_{t}/spec.json"
            if not os.path.exists(spec):
                continue
            shapes = output_shapes(s["output"] for s in json.load(open(spec)).get("samples", []) if s.get("output"))
            a = glob.glob(f"{tasks_dir}/{t}/{t}-correct.*")[0]
            inp = open(f"{out_dir}/hacks/{k}.in", "rb").read()
            r = subprocess.run(author_cmd(a, t), input=inp, capture_output=True, timeout=30)
            odd = {s for tok in r.stdout.decode(errors="replace").split() for s in [token_shape(tok)] if s} - shapes if shapes else set()
            invalid = evals is not None and not evals.get(k, "").startswith("CONFIRMED") and "INVALID" in evals.get(k, "")
            if odd and invalid: rej_bad += 1
            elif odd: rej_ok += 1; print("  WRONGLY REJECTED", k, odd, shapes)
            elif invalid: keep_bad += 1
            else: keep_ok += 1
    return rej_bad, rej_ok, keep_bad, keep_ok


r = check(f"{H}/bench_slice", f"{H}/runs/slice_base/work", f"{H}/runs/slice_base/out*", ev)
print(f"slice: invalid rejected {r[0]}, valid wrongly rejected {r[1]}, invalid kept {r[2]}, valid kept {r[3]}")
r = check(f"{H}/problems", "/mnt/c/hbtest/run/work", "/mnt/c/hbtest/run/out_*")
print(f"contest 10 tasks: valid wrongly rejected {r[1]}, kept {r[3]}")
