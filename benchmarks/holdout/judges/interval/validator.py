import sys

try:
    n, *bounds = map(int, sys.stdin.read().split())
    valid = 1 <= n <= 12 and len(bounds) == 2 * n
    valid = valid and all(0 <= a < b <= 30 for a, b in zip(bounds[::2], bounds[1::2]))
except ValueError:
    valid = False
sys.exit(0 if valid else 1)
