import sys

try:
    header, *rows = sys.stdin.read().splitlines()
    h, w = map(int, header.split())
    valid = 1 <= h <= 8 and 1 <= w <= 8 and len(rows) == h
    valid = valid and all(len(row) == w and set(row) <= {".", "#"} for row in rows)
    valid = valid and rows[0][0] == rows[-1][-1] == "."
except ValueError:
    valid = False
sys.exit(0 if valid else 1)
