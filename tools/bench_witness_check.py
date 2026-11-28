"""Sanity check of the benchmark + evaluator: the dataset witness tests, submitted as 'hacks', must be confirmed."""
import json, os, shutil
H = os.path.expanduser("~/hack")
man = json.load(open(f"{H}/bench_judges/manifest.json"))
out = f"{H}/runs/bench_witness/out"
shutil.rmtree(f"{H}/runs/bench_witness", ignore_errors=True)
os.makedirs(f"{out}/hacks")
hacks = {}
for m in man:
    for t in m["targets"]:
        k = f"{m['id']}-{t['sol']}"
        shutil.copy(f"{H}/bench_judges/{m['id']}/tests/{t['witness_test']}.in", f"{out}/hacks/{k}.in")
        hacks[k] = {"verdict": t["dataset_failure"], "strategy": "dataset_witness"}
json.dump({"hacks": hacks}, open(f"{out}/state.json", "w"))
print(len(hacks), "witness hacks written")
