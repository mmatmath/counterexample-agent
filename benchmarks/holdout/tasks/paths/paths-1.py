from collections import deque
import sys

it = iter(map(int, sys.stdin.read().split()))
n, m = next(it), next(it)
edges = [[] for _ in range(n + 1)]
for _ in range(m):
    u, v, w = next(it), next(it), next(it)
    edges[u].append((v, w))
distance = {1: 0}
queue = deque([1])
while queue:
    u = queue.popleft()
    for v, w in edges[u]:
        if v not in distance:
            distance[v] = distance[u] + w
            queue.append(v)
print(distance.get(n, -1))
