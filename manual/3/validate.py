import re
import sys

data = sys.stdin.buffer.read().decode("ascii")
lines = data.split("\n")
if lines and lines[-1] == "":
    lines.pop()
NUM = re.compile(r"[1-9][0-9]*")
if not lines or not NUM.fullmatch(lines[0]):
    sys.exit("bad N")
n = int(lines[0])
if not 1 <= n <= 1000:
    sys.exit("N out of range")
if len(lines) != n + 3:
    sys.exit(f"expected {n + 3} lines, got {len(lines)}")
names = lines[1:n + 1]
for s in names:
    if not re.fullmatch(r"[a-z]{1,2000}", s):
        sys.exit(f"bad name {s[:30]!r}")
if len(set(names)) != n:
    sys.exit("names are not distinct")
if not NUM.fullmatch(lines[n + 1]):
    sys.exit("bad k")
k = int(lines[n + 1])
if not 1 <= k <= 10:
    sys.exit("k out of range")
a = lines[n + 2].split(" ")
if len(a) != k or not all(NUM.fullmatch(x) and int(x) <= n for x in a):
    sys.exit("bad a_i")
