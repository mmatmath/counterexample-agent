from collections import deque

h, w = map(int, input().split())
grid = [input() for _ in range(h)]
queue = deque([(0, 0, 0)])
seen = {(0, 0)}
answer = -1
while queue:
    r, c, d = queue.popleft()
    if (r, c) == (h - 1, w - 1):
        answer = d
        break
    for nr, nc in ((r + 1, c), (r - 1, c), (r, c + 1), (r, c - 1), (r + 1, c + 1)):
        if 0 <= nr < h and 0 <= nc < w and grid[nr][nc] == "." and (nr, nc) not in seen:
            seen.add((nr, nc))
            queue.append((nr, nc, d + 1))
print(answer)
