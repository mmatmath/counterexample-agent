import re
import sys

# Strict reading: positive integers without leading zeros, <= 5000 digits,
# whole input <= 1,000,000 bytes.
data = sys.stdin.buffer.read()
if len(data) > 1_000_000:
    sys.exit(f"input is {len(data)} bytes > 1e6")
lines = data.decode("ascii").split("\n")
if lines and lines[-1] == "":
    lines.pop()
NUM = re.compile(r"[1-9][0-9]*")
if not lines or not NUM.fullmatch(lines[0]):
    sys.exit("bad N")
n = int(lines[0])
if not 1 <= n <= 10**6:
    sys.exit("N out of range")
if len(lines) != n + 1:
    sys.exit(f"expected {n + 1} lines, got {len(lines)}")
for ln in lines[1:]:
    if not NUM.fullmatch(ln):
        sys.exit(f"bad number {ln[:30]!r}")
    if len(ln) > 5000:
        sys.exit("number longer than 5000 digits")
