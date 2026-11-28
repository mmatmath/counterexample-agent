"""Merge several out dirs of parallel `run.py hunt` processes into one (hacks/, state.json, log.jsonl).
usage: python3 merge_runs.py DEST SRC1 SRC2 ..."""
import json, os, shutil, sys

dest, srcs = sys.argv[1], sys.argv[2:]
os.makedirs(os.path.join(dest, "hacks"), exist_ok=True)
state = {"hacks": {}}
with open(os.path.join(dest, "log.jsonl"), "w", encoding="utf-8") as log:
    for s in srcs:
        st = os.path.join(s, "state.json")
        if os.path.exists(st):
            for k, v in json.load(open(st))["hacks"].items():
                src = os.path.join(s, "hacks", k + ".in")
                if os.path.exists(src) and k not in state["hacks"]:
                    state["hacks"][k] = v
                    shutil.copy(src, os.path.join(dest, "hacks", k + ".in"))
        lp = os.path.join(s, "log.jsonl")
        if os.path.exists(lp):
            log.write(open(lp, encoding="utf-8").read())
json.dump(state, open(os.path.join(dest, "state.json"), "w"), ensure_ascii=False, indent=1)
print(f"merged {len(state['hacks'])} hacks from {len(srcs)} dirs -> {dest}")
