import sys

it = iter(map(int, sys.stdin.read().split()))
n = next(it)
intervals = [(next(it), next(it), i) for i in range(1, n + 1)]
chosen, end = [], -1
for left, right, index in sorted(intervals, key=lambda item: item[1]):
    if left >= end:
        chosen.append(index)
        end = right
print(len(chosen), *chosen)
