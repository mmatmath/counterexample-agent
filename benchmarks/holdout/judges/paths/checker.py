from itertools import batched
from pathlib import Path
import sys

n, _, *values = map(int, Path(sys.argv[1]).read_text(encoding="utf-8").split())
inf = float("inf")
dist = [[inf] * n for _ in range(n)]
for i in range(n):
    dist[i][i] = 0
for u, v, w in batched(values, 3):
    dist[u - 1][v - 1] = min(dist[u - 1][v - 1], w)
for k in range(n):
    for i in range(n):
        for j in range(n):
            dist[i][j] = min(dist[i][j], dist[i][k] + dist[k][j])
expected = -1 if dist[0][-1] == inf else dist[0][-1]
out = Path(sys.argv[2]).read_text(encoding="utf-8").split()
sys.exit(0 if out == [str(expected)] else 1)
