from heapq import heappop, heappush
import sys

it = iter(map(int, sys.stdin.read().split()))
n, m = next(it), next(it)
edges = [[] for _ in range(n + 1)]
for _ in range(m):
    u, v, w = next(it), next(it), next(it)
    edges[u].append((v, w))
best = {1: 0}
queue = [(0, 1)]
while queue:
    distance, u = heappop(queue)
    if distance != best[u]:
        continue
    for v, w in edges[u]:
        if distance + w < best.get(v, float("inf")):
            best[v] = distance + w
            heappush(queue, (distance + w, v))
print(best.get(n, -1))
