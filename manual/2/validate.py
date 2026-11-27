import re
import sys

data = sys.stdin.buffer.read().decode("ascii")
lines = data.split("\n")
if lines and lines[-1] == "":
    lines.pop()
if len(lines) != 2:
    sys.exit("expected two lines")
for x in lines:
    if not re.fullmatch(r"[1-9][0-9]*", x):
        sys.exit(f"bad natural number {x!r}")
    if int(x) > 10**9:
        sys.exit(f"{x} > 10^9")
