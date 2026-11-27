import re
import sys

# The statement's own sample writes "14 00", so leading zeros are accepted.
data = sys.stdin.buffer.read().decode("ascii")
lines = data.split("\n")
if lines and lines[-1] == "":
    lines.pop()
if not lines or not re.fullmatch(r"[1-9][0-9]*", lines[0]):
    sys.exit("bad N")
n = int(lines[0])
if not 1 <= n <= 1000:
    sys.exit("N out of range")
if len(lines) != n + 1:
    sys.exit(f"expected {n + 1} lines, got {len(lines)}")
for ln in lines[1:]:
    parts = ln.split(" ")
    if len(parts) != 4 or not all(re.fullmatch(r"[0-9]+", x) for x in parts):
        sys.exit(f"bad line {ln!r}")
    h1, m1, h2, m2 = map(int, parts)
    if not (0 <= h1 <= 23 and 0 <= h2 <= 23 and 0 <= m1 <= 59 and 0 <= m2 <= 59):
        sys.exit(f"time out of range {ln!r}")
