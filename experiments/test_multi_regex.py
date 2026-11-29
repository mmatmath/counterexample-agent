import os, sys, glob, collections
sys.path.insert(0, os.path.expanduser("~/hack/hackbot"))
import run as R
H = os.path.expanduser("~/hack")
print("== contest tasks:")
for t in range(1, 11):
    st = open(f"{H}/problems/{t}/statement.md").read()
    m = R.MULTI_RE.search(st)
    print(f"  {t}: multi={m.group(0) if m else '-'}  eps={R.statement_eps(st)}")
print("== bench200 (all exact-answer by construction):")
hits, eps = collections.Counter(), collections.Counter()
n = 0
for d in sorted(glob.glob(f"{H}/bench200/*/statement.md")):
    st = open(d).read(); n += 1
    m = R.MULTI_RE.search(st)
    if m:
        hits[m.group(0).lower()] += 1
    e = R.statement_eps(st)
    if e:
        eps[e] += 1
print(f"  flagged multi: {sum(hits.values())}/{n}", dict(hits.most_common(8)))
print(f"  eps found: {dict(eps)}")
