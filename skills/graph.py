"""Small undirected graphs and trees, with optional connectivity."""

from itertools import combinations

from .fields import resolve


def dimensions(block, names):
    n = resolve(block["vertices"], names)
    m = n - 1 if block.get("tree") else resolve(block["edges"], names)
    return n, m


def generate(block, names, rng, mode):
    n, m = dimensions(block, names)
    if not (1 <= n <= 64 and 0 <= m <= 512):
        raise ValueError("Graph exceeds local generation limits")
    edges = []
    if block.get("connected") or block.get("tree"):
        if m < n - 1:
            raise ValueError("Too few edges for connectivity")
        order = list(range(1, n + 1))
        if mode == "random":
            rng.shuffle(order)
        for index in range(1, n):
            previous = index - 1 if mode == "min" else 0 if mode == "max" else rng.randrange(index)
            edges.append(tuple(sorted((order[previous], order[index]))))
    options = list(combinations(range(1, n + 1), 2))
    if block.get("parallel"):
        if m > len(edges) and not options:
            raise ValueError("No allowable edges")
        edges.extend(rng.choices(options, k=m - len(edges)))
    else:
        used = set(edges)
        edges.extend(rng.sample([edge for edge in options if edge not in used], m - len(edges)))
    return [[str(a), str(b)] for a, b in edges]


def validate(block, names, rows):
    n, m = dimensions(block, names)
    if n < 1 or len(rows) != m:
        raise ValueError("Wrong graph dimensions")
    neighbors = {}
    seen = set()
    for row in rows:
        a, b = map(int, row)
        if not (1 <= a <= n and 1 <= b <= n and a != b):
            raise ValueError("Invalid edge endpoints")
        edge = (min(a, b), max(a, b))
        if edge in seen and (not block.get("parallel") or block.get("tree")):
            raise ValueError("Duplicate edge")
        seen.add(edge)
        neighbors.setdefault(a, []).append(b)
        neighbors.setdefault(b, []).append(a)
    if block.get("connected") or block.get("tree"):
        reached, pending = {1}, [1]
        while pending:
            for vertex in neighbors.get(pending.pop(), ()):
                if vertex not in reached:
                    reached.add(vertex)
                    pending.append(vertex)
        if len(reached) != n:
            raise ValueError("Disconnected graph")
