"""Scores must be non-increasing, in [0, 2(K-1)], and realizable: each game
splits 2 points, so a sequence is realizable iff the total is K(K-1) and every
set of j weakest teams has at least j(j-1) points (flow / Landau condition)."""
import re
import sys

data = sys.stdin.buffer.read().decode("ascii")
lines = data.split("\n")
if lines and lines[-1] == "":
    lines.pop()
if len(lines) != 2 or not re.fullmatch(r"[1-9][0-9]*", lines[0]):
    sys.exit("expected K and one line of scores")
k = int(lines[0])
if not 1 <= k <= 100:
    sys.exit("K out of range")
parts = lines[1].split(" ")
if len(parts) != k or not all(re.fullmatch(r"0|[1-9][0-9]*", x) for x in parts):
    sys.exit("bad scores")
s = [int(x) for x in parts]
if any(x > 2 * (k - 1) for x in s):
    sys.exit("score above 2(K-1)")
if any(s[i] < s[i + 1] for i in range(k - 1)):
    sys.exit("scores are not non-increasing")
if sum(s) != k * (k - 1):
    sys.exit("total is not K(K-1)")
asc = sorted(s)
acc = 0
for j in range(1, k + 1):
    acc += asc[j - 1]
    if acc < j * (j - 1):
        sys.exit(f"the {j} weakest teams have too few points")
