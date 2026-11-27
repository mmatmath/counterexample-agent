import random
import sys

seed, mode = int(sys.argv[1]), sys.argv[2]
r = random.Random(seed)


def tm(coarse):
    if coarse:
        return r.choice([0, 1, 2, 12, 22, 23]), r.choice([0, 1, 30, 59])
    return r.randint(0, 23), r.randint(0, 59)


def office(coarse):
    k = r.random()
    h1, m1 = tm(coarse)
    if k < 0.15:  # round the clock
        return h1, m1, h1, m1
    if k < 0.25:  # one minute
        t = (h1 * 60 + m1 + 1) % 1440
        return h1, m1, t // 60, t % 60
    h2, m2 = tm(coarse)
    return h1, m1, h2, m2


if mode == "small":
    n = r.randint(1, 4)
    rows = [office(r.random() < 0.7) for _ in range(n)]
elif mode == "edge":
    k = r.randrange(5)
    n = r.choice([1, 2, 3, 1000])
    if k == 0:
        rows = [(h, m, h, m) for h, m in [tm(False) for _ in range(n)]]  # all 24h, different anchors
    elif k == 1:
        rows = [(0, 0, 0, 0)] * n
    elif k == 2:
        rows = [(23, 59, 0, 0)] * n if r.random() < 0.5 else [(0, 0, 23, 59)] * n
    elif k == 3:
        rows = [office(True) for _ in range(n)]
    else:
        rows = [(22, 0, 2, 0)] + [office(False) for _ in range(n - 1)]
else:  # max
    n = 1000
    rows = [office(r.random() < 0.5) for _ in range(n)]

print(len(rows))
for row in rows:
    print(*row)
