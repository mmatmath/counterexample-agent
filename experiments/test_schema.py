"""Unit tests of the deterministic schema checker (no model)."""
import os, sys
sys.path.insert(0, os.path.expanduser("~/hack/hackbot"))
from hb.schema import check, well_formed

multi = {"blocks": [{"fields": [{"name": "t", "type": "int", "min": 1, "max": 10000}]},
                    {"repeat": "t", "fields": [{"name": "n", "type": "int", "min": 1, "max": 200000}],
                     "blocks": [{"repeat": "n", "fields": [{"type": "int", "min": 1, "max": 1000000000}]}]}],
         "sums": [{"field": "n", "max": 5}]}
graph = {"blocks": [{"fields": [{"name": "n", "type": "int", "min": 2, "max": 100}, {"name": "m", "type": "int", "min": 1, "max": 1000}]},
                    {"repeat": "m", "fields": [{"type": "int", "min": 1, "max": "n"}, {"type": "int", "min": 1, "max": "n"}]}]}
pairs = {"blocks": [{"fields": [{"name": "n", "type": "int", "min": 1, "max": 2000}]},
                    {"repeat": "n", "fields": [{"type": "int", "min": 1, "max": 2000}, {"type": "int", "min": 1, "max": 10**9}]}]}
strs = {"blocks": [{"fields": [{"name": "n", "type": "int", "min": 1, "max": 10}]},
                   {"repeat": "n", "fields": [{"type": "str", "min_len": 1, "max_len": 5, "alphabet": "a-z"}]}]}
cases = [
    (multi, "2\n3\n1 2 3\n2\n5 6\n", None),
    (multi, "2\n3\n1 2 3\n3\n5 6\n", "ended too early"),           # count mismatch
    (multi, "2\n3\n1 2 3\n2\n5 6 7\n", "extra tokens"),
    (multi, "2\n3\n1 0 3\n2\n5 6\n", "outside"),                   # value 0 < 1
    (multi, "1\n6\n1 1 1 1 1 1\n", "sum of n"),                     # sum constraint
    (graph, "3 2\n1 2\n2 3\n", None),
    (graph, "3 2\n1 2\n2 4\n", "outside [1, 3]"),                   # bound refers to n
    (pairs, "2\n1 210886233\n0 70189682\n", "outside [1, 2000]"),   # the bench200 #63 failure: t_i = 0
    (strs, "2\nab\ncde\n", None),
    (strs, "2\nab\ncDe\n", "characters outside"),
    (strs, "2\nab\nabcdef\n", "length"),
]
fail = 0
for sch, inp, expect in cases:
    r = check(sch, inp)
    ok = (r is None) if expect is None else (r is not None and expect in r)
    fail += not ok
    print("OK  " if ok else "FAIL", repr(inp[:30]), "->", r)
print("well_formed:", well_formed(multi), well_formed({"blocks": []}), well_formed({"x": 1}))
print("ALL PASSED" if fail == 0 else f"{fail} FAILED")
