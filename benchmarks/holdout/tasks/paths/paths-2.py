import sys

it = iter(map(int, sys.stdin.read().split()))
n, m = next(it), next(it)
edges = {}
for _ in range(m):
    u, v, w = next(it), next(it), next(it)
    edges[u, v] = w
best = [10**8] * (n + 1)
best[1] = 0
for _ in range(n - 1):
    for (u, v), w in edges.items():
        best[v] = min(best[v], best[u] + w)
print(-1 if best[n] == 10**8 else best[n])
