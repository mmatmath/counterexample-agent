"""Inputs come from simulating a real tournament, so they are always realizable."""
import random
import sys

seed, mode = int(sys.argv[1]), sys.argv[2]
r = random.Random(seed)


def tournament(k, p_draw, skill=False):
    pts = [0] * k
    strength = [r.random() for _ in range(k)]
    for i in range(k):
        for j in range(i + 1, k):
            x = r.random()
            if x < p_draw:
                pts[i] += 1
                pts[j] += 1
            else:
                win_i = strength[i] > strength[j] if skill else r.random() < 0.5
                pts[i if win_i else j] += 2
    return sorted(pts, reverse=True)


if mode == "small":
    k = r.randint(1, 6)
    pts = tournament(k, r.choice([0.0, 0.3, 0.6, 1.0]), r.random() < 0.3)
elif mode == "edge":
    k = r.choice([1, 2, 3, r.randint(2, 15), 100])
    pts = tournament(k, r.choice([0.0, 1.0, 0.5, 0.05, 0.95]), r.random() < 0.5)
else:
    k = 100
    pts = tournament(k, r.choice([0.0, 0.3, 1.0]), seed % 2 == 0)

print(k)
print(*pts)
