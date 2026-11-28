from itertools import batched
import sys

try:
    n, m, *values = map(int, sys.stdin.read().split())
    valid = 2 <= n <= 8 and 0 <= m <= 20 and len(values) == 3 * m
    valid = valid and all(1 <= u <= n and 1 <= v <= n and u != v and 1 <= w <= 99
                          for u, v, w in batched(values, 3))
except ValueError:
    valid = False
sys.exit(0 if valid else 1)
