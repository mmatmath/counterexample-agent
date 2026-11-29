"""genlib: tested building blocks for test generators written by the model (stdlib only).
Every function takes `rng` (random.Random) and returns plain Python values; vertices are 1-indexed.
The model's gen.py does `import genlib as G` and only has to assemble the input format."""
import random

# numbers that break 32/64-bit arithmetic, float precision and modular code
SPECIAL = [0, 1, 2, 3, 2**31 - 1, 2**31, 2**32 - 1, 2**32, 2**53, 2**53 + 1, 2**62, 2**63 - 1,
           10**9, 10**9 + 7, 998244353, 10**18]


def special(lo, hi):
    """Boundary / overflow values inside [lo, hi]."""
    vals = {lo, lo + 1, hi - 1, hi, (lo + hi) // 2} | {v for v in SPECIAL if lo <= v <= hi} | \
           {-v for v in SPECIAL if lo <= -v <= hi}
    return sorted(v for v in vals if lo <= v <= hi)


def array(n, lo, hi, rng, kind="random"):
    """kind: random, sorted, reverse, equal, few, alternating, boundary, organ, sawtooth, distinct."""
    if kind == "distinct":
        return distinct_ints(n, lo, hi, rng)
    if kind == "equal":
        v = rng.randint(lo, hi)
        return [v] * n
    if kind == "few":
        pool = [rng.randint(lo, hi) for _ in range(rng.randint(1, 3))]
        return [rng.choice(pool) for _ in range(n)]
    if kind == "alternating":
        a, b = rng.randint(lo, hi), rng.randint(lo, hi)
        return [a if i % 2 == 0 else b for i in range(n)]
    if kind == "boundary":
        pool = special(lo, hi)
        return [rng.choice(pool) for _ in range(n)]
    a = [rng.randint(lo, hi) for _ in range(n)]
    if kind == "sorted":
        a.sort()
    elif kind == "reverse":
        a.sort(reverse=True)
    elif kind == "organ":
        a.sort()
        a = a[::2] + a[1::2][::-1]
    elif kind == "sawtooth":
        k = max(1, rng.randint(1, max(1, n // 2)))
        a = [lo + (i % k) * max(1, (hi - lo) // max(1, k)) for i in range(n)]
        a = [min(hi, x) for x in a]
    return a


def distinct_ints(n, lo, hi, rng):
    if hi - lo + 1 < n:
        raise ValueError("range too small for distinct values")
    if hi - lo + 1 <= 4 * n:
        v = list(range(lo, hi + 1))
        rng.shuffle(v)
        return v[:n]
    seen = set()
    while len(seen) < n:
        seen.add(rng.randint(lo, hi))
    v = list(seen)
    rng.shuffle(v)
    return v


def permutation(n, rng, kind="random"):
    """kind: random, identity, reverse, cycle (one big cycle)."""
    p = list(range(1, n + 1))
    if kind == "reverse":
        p.reverse()
    elif kind == "cycle":
        order = p[:]
        rng.shuffle(order)
        p = [0] * n
        for i in range(n):
            p[order[i] - 1] = order[(i + 1) % n]
    elif kind == "random":
        rng.shuffle(p)
    return p


def split_sum(total, parts, rng, min_part=1):
    """`parts` integers >= min_part summing to `total` (e.g. sizes of test cases under a sum limit)."""
    if parts * min_part > total:
        raise ValueError("total too small")
    rest = total - parts * min_part
    cuts = sorted(rng.randint(0, rest) for _ in range(parts - 1))
    sizes, prev = [], 0
    for c in cuts + [rest]:
        sizes.append(c - prev + min_part)
        prev = c
    return sizes


def tree_edges(n, rng, shape="random", relabel=True):
    """Edges (u, v) of a tree on 1..n. shape: random, path, star, caterpillar, binary, broom, deep."""
    if n <= 1:
        return []
    par = [0] * (n + 1)
    for v in range(2, n + 1):
        if shape == "path":
            par[v] = v - 1
        elif shape == "star":
            par[v] = 1
        elif shape == "binary":
            par[v] = v // 2
        elif shape == "caterpillar":
            spine = max(2, n // 2)
            par[v] = v - 1 if v <= spine else rng.randint(1, spine)
        elif shape == "broom":
            handle = max(2, n // 2)
            par[v] = v - 1 if v <= handle else handle
        elif shape == "deep":
            par[v] = v - 1 if rng.random() < 0.9 else rng.randint(max(1, v - 5), v - 1)
        else:
            par[v] = rng.randint(1, v - 1)
    lab = list(range(1, n + 1))
    if relabel:
        rng.shuffle(lab)
    edges = [(lab[par[v] - 1], lab[v - 1]) for v in range(2, n + 1)]
    rng.shuffle(edges)
    return [(a, b) if rng.random() < 0.5 else (b, a) for a, b in edges]


def connected_graph(n, m, rng, shape="random"):
    """Simple connected undirected graph: n vertices, m edges (n-1 <= m <= n(n-1)/2), no loops / multi-edges."""
    m = max(n - 1, min(m, n * (n - 1) // 2))
    edges = tree_edges(n, rng, shape)
    have = {(min(a, b), max(a, b)) for a, b in edges}
    if m > n * (n - 1) // 4:          # dense: enumerate the complement
        rest = [(a, b) for a in range(1, n + 1) for b in range(a + 1, n + 1) if (a, b) not in have]
        rng.shuffle(rest)
        edges += rest[:m - len(edges)]
    else:
        while len(edges) < m:
            a, b = rng.randint(1, n), rng.randint(1, n)
            if a != b and (min(a, b), max(a, b)) not in have:
                have.add((min(a, b), max(a, b)))
                edges.append((a, b))
    rng.shuffle(edges)
    return edges


def random_graph(n, m, rng, allow_loops=False, allow_multi=False):
    """Not necessarily connected (e.g. many components / isolated vertices)."""
    edges, have = [], set()
    limit = n * (n - 1) // 2 + (n if allow_loops else 0)
    m = m if allow_multi else min(m, limit)
    while len(edges) < m:
        a, b = rng.randint(1, n), rng.randint(1, n)
        if a == b and not allow_loops:
            continue
        key = (min(a, b), max(a, b))
        if not allow_multi and key in have:
            continue
        have.add(key)
        edges.append((a, b))
    return edges


def dag_edges(n, m, rng):
    """Edges u->v of a DAG (topological order hidden by relabelling)."""
    order = permutation(n, rng)
    m = min(m, n * (n - 1) // 2)
    have, edges = set(), []
    while len(edges) < m:
        i, j = sorted(rng.sample(range(n), 2))
        if (i, j) not in have:
            have.add((i, j))
            edges.append((order[i], order[j]))
    return edges


def weights(k, lo, hi, rng, kind="random"):
    return array(k, lo, hi, rng, kind)


def string(n, rng, alphabet="ab", kind="random"):
    """kind: random, same, periodic, palindrome, fibonacci, thue_morse, sorted."""
    if kind == "same":
        return rng.choice(alphabet) * n
    if kind == "periodic":
        p = "".join(rng.choice(alphabet) for _ in range(rng.randint(1, 3)))
        return (p * (n // len(p) + 1))[:n]
    if kind == "palindrome":
        h = "".join(rng.choice(alphabet) for _ in range((n + 1) // 2))
        return (h + h[::-1][n % 2:])[:n]
    if kind == "fibonacci":
        a, b = alphabet[0], alphabet[0] + (alphabet[1] if len(alphabet) > 1 else alphabet[0])
        while len(b) < n:
            a, b = b, b + a
        return b[:n]
    if kind == "thue_morse":
        x, y = alphabet[0], alphabet[1] if len(alphabet) > 1 else alphabet[0]
        return "".join(y if bin(i).count("1") % 2 else x for i in range(n))
    s = [rng.choice(alphabet) for _ in range(n)]
    if kind == "sorted":
        s.sort()
    return "".join(s)


def strings_common_prefix(k, length, rng, alphabet="ab", prefix_len=None):
    """k strings sharing a long common prefix (nested / near-duplicate keys)."""
    prefix_len = length - 1 if prefix_len is None else prefix_len
    pre = string(prefix_len, rng, alphabet)
    return [pre + string(length - prefix_len, rng, alphabet) for _ in range(k)]


def grid(h, w, rng, chars=".#", density=0.3):
    return ["".join(chars[1] if rng.random() < density else chars[0] for _ in range(w)) for _ in range(h)]


def lines(*rows):
    """Format rows: ints / strings / lists -> one text block ending with a newline."""
    out = []
    for r in rows:
        out.append(" ".join(map(str, r)) if isinstance(r, (list, tuple)) else str(r))
    return "\n".join(out) + "\n"


def edges_text(edges):
    return "\n".join(f"{a} {b}" for a, b in edges)


if __name__ == "__main__":        # self-test
    r = random.Random(1)
    for shape in ("random", "path", "star", "caterpillar", "binary", "broom", "deep"):
        e = tree_edges(50, r, shape)
        par = list(range(51))

        def f(x):
            while par[x] != x:
                par[x] = par[par[x]]
                x = par[x]
            return x
        for a, b in e:
            assert f(a) != f(b), shape
            par[f(a)] = f(b)
        assert len(e) == 49
    g = connected_graph(30, 100, r)
    assert len(g) == 100 and len({(min(a, b), max(a, b)) for a, b in g}) == 100 and all(a != b for a, b in g)
    assert len(connected_graph(10, 45, r)) == 45
    assert sorted(permutation(20, r, "cycle")) == list(range(1, 21))
    assert sum(split_sum(100, 7, r)) == 100
    assert len(set(distinct_ints(1000, 1, 10**9, r))) == 1000
    assert len(string(17, r, "ab", "thue_morse")) == 17
    pal = string(7, r, "abc", "palindrome")
    assert pal == pal[::-1] and len(pal) == 7
    assert len(dag_edges(10, 20, r)) == 20
    for k in ("random", "sorted", "reverse", "equal", "few", "alternating", "boundary", "organ", "sawtooth", "distinct"):
        a = array(30, -5, 10**9, r, k)
        assert len(a) == 30 and all(-5 <= x <= 10**9 for x in a), k
    print("genlib self-test OK")
