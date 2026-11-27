import re
import sys

data = sys.stdin.buffer.read().decode("ascii")
lines = data.split("\n")
if lines and lines[-1] == "":
    lines.pop()
if len(lines) != 1:
    sys.exit("expected one line")
parts = lines[0].split(" ")
if len(parts) != 5:
    sys.exit("expected 5 numbers")
for x in parts:
    if not re.fullmatch(r"[1-9][0-9]*", x):
        sys.exit(f"bad positive integer {x!r}")
    if int(x) > 10**6:
        sys.exit(f"{x} > 10^6")
