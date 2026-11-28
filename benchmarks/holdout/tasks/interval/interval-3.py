import sys

it = iter(map(int, sys.stdin.read().split()))
n = next(it)
intervals = [(next(it), next(it), i) for i in range(1, n + 1)]
chosen, start = [], 31
for left, right, index in sorted(intervals, key=lambda item: item[0], reverse=True):
    if right <= start:
        chosen.append(index)
        start = left
print(len(chosen), *chosen)
