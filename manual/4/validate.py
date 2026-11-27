import re
import sys

INT = re.compile(r"[1-9][0-9]*")


def fail(msg):
    print(msg, file=sys.stderr)
    sys.exit(1)


def ints(line, cnt, lo, hi, what):
    parts = line.split(" ")
    if len(parts) != cnt:
        fail(f"{what}: expected {cnt} numbers, got {len(parts)}")
    out = []
    for x in parts:
        if not INT.fullmatch(x):
            fail(f"{what}: bad integer {x!r}")
        v = int(x)
        if not lo <= v <= hi:
            fail(f"{what}: {v} out of [{lo}, {hi}]")
        out.append(v)
    return out


data = sys.stdin.buffer.read().decode("ascii")
lines = data.split("\n")
if lines and lines[-1] == "":
    lines.pop()
if len(lines) != 3:
    fail(f"expected 3 lines, got {len(lines)}")
n, m = ints(lines[0], 2, 1, 10**9, "first line")
if not 1 <= n <= 100:
    fail("N out of range")
if not 1 <= m <= 10000:
    fail("M out of range")
ints(lines[1], n, 1, 100, "weights")
ints(lines[2], n, 1, 100, "costs")
