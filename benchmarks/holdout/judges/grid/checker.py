from pathlib import Path
import sys

_, *rows = Path(sys.argv[1]).read_text(encoding="utf-8").splitlines()
h, w = len(rows), len(rows[0])
opened = {(r, c) for r in range(h) for c in range(w) if rows[r][c] == "."}
frontier, answer, distance = {(0, 0)}, -1, 0
while frontier:
    if (h - 1, w - 1) in frontier:
        answer = distance
        break
    opened -= frontier
    frontier = {(r + dr, c + dc) for (r, c) in frontier
                for (dr, dc) in ((1, 0), (0, 1), (-1, 0), (0, -1))} & opened
    distance += 1
out = Path(sys.argv[2]).read_text(encoding="utf-8").split()
sys.exit(0 if out == [str(answer)] else 1)
