import re
import sys

data = sys.stdin.buffer.read().decode("ascii")
lines = data.split("\n")
if lines and lines[-1] == "":
    lines.pop()
NUM = re.compile(r"[1-9][0-9]*")


def pair(ln):
    p = ln.split(" ")
    if len(p) != 2 or not all(NUM.fullmatch(x) for x in p):
        sys.exit(f"bad line {ln!r}")
    return int(p[0]), int(p[1])


n, m = pair(lines[0])
if not (2 <= n <= 10**5 and 1 <= m <= 10**5):
    sys.exit("N or M out of range")
if len(lines) != m + 2:
    sys.exit(f"expected {m + 2} lines, got {len(lines)}")
parent = list(range(n + 1))


def find(x):
    while parent[x] != x:
        parent[x] = parent[parent[x]]
        x = parent[x]
    return x


comps = n
for ln in lines[1:m + 1]:
    a, b = pair(ln)
    if not (1 <= a <= n and 1 <= b <= n) or a == b:
        sys.exit(f"bad edge {ln!r}")
    ra, rb = find(a), find(b)
    if ra != rb:
        parent[ra] = rb
        comps -= 1
if comps != 1:
    sys.exit("graph is not connected")
s, t = pair(lines[-1])
if not (1 <= s <= n and 1 <= t <= n) or s == t:
    sys.exit("bad S/T")
