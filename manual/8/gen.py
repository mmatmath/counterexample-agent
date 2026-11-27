import random
import sys

seed, mode = int(sys.argv[1]), sys.argv[2]
r = random.Random(seed)


def tree(n, shape):
    edges = []
    for v in range(2, n + 1):
        if shape == "path":
            u = v - 1
        elif shape == "star":
            u = 1
        else:
            u = r.randint(max(1, v - 3) if shape == "deep" else 1, v - 1)
        edges.append((u, v))
    return edges


def graph(n, m, shape):
    edges = tree(n, shape)
    while len(edges) < m:
        a, b = r.randint(1, n), r.randint(1, n)
        if a != b:
            edges.append((a, b))
    perm = list(range(1, n + 1))
    r.shuffle(perm)
    edges = [(perm[a - 1], perm[b - 1]) for a, b in edges]
    edges = [(b, a) if r.random() < 0.5 else (a, b) for a, b in edges]
    r.shuffle(edges)
    return edges


if mode == "small":
    n = r.randint(2, 7)
    m = r.randint(n - 1, n + 5)
    edges = graph(n, m, r.choice(["rand", "path", "star"]))
    s, t = r.sample(range(1, n + 1), 2)
elif mode == "edge":
    k = r.randrange(4)
    if k == 0:  # only parallel edges between two vertices
        n = 2
        edges = [(1, 2) if r.random() < 0.5 else (2, 1) for _ in range(r.randint(1, 5))]
    elif k == 1:  # cycle: two shortest paths when even
        n = r.randint(3, 8)
        edges = [(i, i % n + 1) for i in range(1, n + 1)]
        edges += [r.choice(edges) for _ in range(r.randint(0, 2))]
        r.shuffle(edges)
    elif k == 2:  # complete graph
        n = r.randint(2, 6)
        edges = [(i, j) for i in range(1, n + 1) for j in range(i + 1, n + 1)]
        r.shuffle(edges)
    else:
        n = r.randint(2, 30)
        edges = graph(n, r.randint(n - 1, 3 * n), "rand")
    s, t = r.sample(range(1, n + 1), 2)
else:  # max
    k = seed % 4
    if k == 0:  # long path plus one extra edge, deep recursion; S and T are its ends
        n = 100000
        edges = [(i, i + 1) for i in range(1, n)] + [(1, n // 2)]
    elif k == 1:
        n, m = 100000, 100000
        edges = graph(n, m, "star")
    elif k == 2:
        n, m = 2, 100000
        edges = [(1, 2)] * m
    else:
        n, m = 1000, 100000
        edges = graph(n, m, "rand")
    s, t = r.sample(range(1, n + 1), 2)
    if k == 0:  # endpoints of the path
        s, t = 1, n

out = [f"{n} {len(edges)}"]
out += [f"{a} {b}" for a, b in edges]
out.append(f"{s} {t}")
sys.stdout.write("\n".join(out) + "\n")
