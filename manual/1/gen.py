import random
import sys

seed, mode = int(sys.argv[1]), sys.argv[2]
r = random.Random(seed)
L = 10**6


def consistent(K2_max):
    """Pick a real house and a flat in it, return (M, K2, P2, N2)."""
    M = r.randint(1, 6)
    per = r.randint(1, 4)
    K2 = r.randint(1, K2_max)
    P2 = (K2 - 1) // (per * M) + 1
    N2 = (K2 - 1) % (per * M) // per + 1
    return M, K2, P2, N2


if mode == "small":
    if r.random() < 0.6:
        M, K2, P2, N2 = consistent(40)
    else:
        M = r.randint(1, 6)
        K2 = r.randint(1, 40)
        P2 = r.randint(1, 5)
        N2 = r.randint(1, 7)
    K1 = r.randint(1, 60)
elif mode == "edge":
    pick = lambda: r.choice([1, 2, 3, L, L - 1, r.randint(1, L)])
    if r.random() < 0.5:
        M = r.choice([1, 2, L, r.randint(1, 1000)])
        per = r.choice([1, 2, r.randint(1, 1000)])
        K2 = r.choice([1, per * M, per * M + 1, r.randint(1, L)])
        K2 = min(max(K2, 1), L)
        P2 = (K2 - 1) // (per * M) + 1
        N2 = (K2 - 1) % (per * M) // per + 1
        K1 = r.choice([1, K2, K2 + 1, max(1, K2 - 1), L, r.randint(1, L)])
    else:
        K1, M, K2, P2, N2 = pick(), pick(), pick(), pick(), pick()
else:  # max
    K1, M, K2, P2, N2 = L, r.choice([1, L, r.randint(1, L)]), r.choice([1, L, r.randint(1, L)]), 1, 1

K1, M, K2, P2, N2 = (min(max(v, 1), L) for v in (K1, M, K2, P2, N2))
print(K1, M, K2, P2, N2)
