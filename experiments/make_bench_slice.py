"""Hard slice of bench200: the N tasks with the most HARD targets, renumbered 1..N (agent-visible tasks + judges)."""
import json, os, shutil, sys
H = os.path.expanduser("~/hack")
N = int(sys.argv[1]) if len(sys.argv) > 1 else 20
man = json.load(open(f"{H}/bench200_judges/manifest.json"))
score = lambda m: (sum(t["difficulty"] == "hard" for t in m["targets"]), sum(t["difficulty"] == "medium" for t in m["targets"]))
pick = sorted(man, key=score, reverse=True)[:N]
out, jud = f"{H}/bench_slice", f"{H}/bench_slice_judges"
shutil.rmtree(out, ignore_errors=True); shutil.rmtree(jud, ignore_errors=True)
os.makedirs(out); os.makedirs(jud)
new_man = []
for i, m in enumerate(pick, 1):
    old = m["id"]
    os.makedirs(f"{out}/{i}")
    for f in os.listdir(f"{H}/bench200/{old}"):
        nf = f.replace(f"{old}-", f"{i}-", 1) if f.startswith(f"{old}-") else f
        shutil.copy(f"{H}/bench200/{old}/{f}", f"{out}/{i}/{nf}")
    shutil.copytree(f"{H}/bench200_judges/{old}", f"{jud}/{i}")
    new_man.append(dict(m, id=str(i), bench200_id=old))
json.dump(new_man, open(f"{jud}/manifest.json", "w"), indent=1)
import collections
c = collections.Counter(t["difficulty"] for m in new_man for t in m["targets"])
print(f"slice: {len(new_man)} tasks, {sum(c.values())} targets, {dict(c)}")
