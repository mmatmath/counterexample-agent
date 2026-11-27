import random
import sys

seed, mode = int(sys.argv[1]), sys.argv[2]
r = random.Random(seed)

if mode == "small":
    n = r.randint(1, 6)
    M = r.randint(1, 30)
    hi = r.choice([3, 10, 20])
    w = [r.randint(1, hi) for _ in range(n)]
    c = [r.randint(1, hi) for _ in range(n)]
elif mode == "edge":
    kind = r.randrange(5)
    n = r.choice([1, 2, 100])
    if kind == 0:      # everything heavier than the knapsack
        M = r.randint(1, 50)
        w = [r.randint(M + 1, 100) if M < 100 else 100 for _ in range(n)]
    elif kind == 1:    # exact fits
        M = r.randint(1, 100)
        w = [r.choice([M, max(1, M // 2), 1]) for _ in range(n)]
    elif kind == 2:    # max capacity
        M = 10000
        w = [100] * n
    elif kind == 3:
        M = 1
        w = [1] * n
    else:
        M = r.randint(1, 10000)
        w = [r.randint(1, 100) for _ in range(n)]
    c = [r.choice([1, 100, r.randint(1, 100)]) for _ in range(n)]
else:  # max
    n, M = 100, r.choice([10000, r.randint(5000, 10000)])
    w = [r.randint(1, 100) for _ in range(n)]
    c = [r.randint(1, 100) for _ in range(n)]

print(n, M)
print(*w)
print(*c)
