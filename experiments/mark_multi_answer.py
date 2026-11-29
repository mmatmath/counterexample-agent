"""Mark benchmark tasks whose statement allows several answers (exact comparison is unsafe there)."""
import json, os, sys
sys.path.insert(0, os.path.expanduser("~/hack/hackbot"))
import run as R
H = os.path.expanduser("~/hack")
for bench, jud in (("bench200", "bench200_judges"), ("bench_slice", "bench_slice_judges")):
    mf = f"{H}/{jud}/manifest.json"
    man = json.load(open(mf))
    n = 0
    for m in man:
        st = open(f"{H}/{bench}/{m['id']}/statement.md").read()
        m["multi_by_statement"] = bool(R.MULTI_RE.search(st))
        n += m["multi_by_statement"]
    json.dump(man, open(mf, "w"), indent=1, ensure_ascii=False)
    clean = [m for m in man if not m["multi_by_statement"]]
    import collections
    c = collections.Counter(t["difficulty"] for m in clean for t in m["targets"])
    print(f"{bench}: multi {n}/{len(man)}; clean {len(clean)} tasks, {sum(c.values())} targets {dict(c)}")
