import re
import sys

data = sys.stdin.buffer.read().decode("ascii")
lines = data.split("\n")
if lines and lines[-1] == "":
    lines.pop()
if len(lines) != 2:
    sys.exit("expected two lines")
if not re.fullmatch(r"[1-9][0-9]*", lines[0]) or int(lines[0]) > 10**9:
    sys.exit("bad M")
a = lines[1].split(" ")
if len(a) != 31:
    sys.exit(f"expected 31 numbers, got {len(a)}")
for x in a:
    if not re.fullmatch(r"[1-9][0-9]*", x) or int(x) > 10**9:
        sys.exit(f"bad a_i {x!r}")
