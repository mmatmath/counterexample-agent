from itertools import accumulate
import sys

it = iter(map(int, sys.stdin.read().split()))
n, q = next(it), next(it)
prefix = list(accumulate((next(it) for _ in range(n)), initial=0))
for _ in range(q):
    left, right = next(it), next(it)
    value = prefix[right] - prefix[left - 1]
    print((value + 2**31) % 2**32 - 2**31)
