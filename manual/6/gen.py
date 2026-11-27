import random
import sys

seed, mode = int(sys.argv[1]), sys.argv[2]
r = random.Random(seed)
L = 10**9

if mode == "small":
    M = r.randint(1, 60)
    hi = r.choice([3, 10, 40])
    a = [r.randint(1, hi) for _ in range(31)]
    if r.random() < 0.3:
        a.sort()
elif mode == "edge":
    k = r.randrange(6)
    M = r.choice([1, L, L - 1, 2**29, 2**29 + 1, r.randint(1, L)])
    if k == 0:
        a = [1] * 31
    elif k == 1:
        a = [L] * 31
    elif k == 2:
        a = [2**i for i in range(31)]
        a = [min(x, L) for x in a]
    elif k == 3:
        a = [min(L, 2**i + r.choice([-1, 0, 1])) or 1 for i in range(31)]
    elif k == 4:
        a = [r.randint(1, L) for _ in range(31)]
    else:
        a = [r.choice([1, L]) for _ in range(31)]
else:
    M = r.choice([L, r.randint(L // 2, L)])
    a = [r.randint(1, L) for _ in range(31)]

print(M)
print(*a)
