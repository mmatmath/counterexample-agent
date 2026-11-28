import sys

try:
    n, q, *values = map(int, sys.stdin.read().split())
    valid = 1 <= n <= 12 and 1 <= q <= 12 and len(values) == n + 2 * q
    valid = valid and all(abs(value) <= 3000000000 for value in values[:n])
    valid = valid and all(1 <= left <= right <= n for left, right in zip(values[n::2], values[n + 1::2]))
except ValueError:
    valid = False
sys.exit(0 if valid else 1)
