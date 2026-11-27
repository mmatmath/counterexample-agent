"""Simple polygons only: no self-intersections, no repeated vertices,
no three consecutive collinear vertices (strictest reading of the statement)."""
import math
import random
import sys

seed, mode = int(sys.argv[1]), sys.argv[2]
r = random.Random(seed)
C = 10**4


def cross(o, a, b):
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def seg_inter(p1, p2, p3, p4):
    def on(a, b, c):
        return min(a[0], b[0]) <= c[0] <= max(a[0], b[0]) and min(a[1], b[1]) <= c[1] <= max(a[1], b[1])
    d1, d2 = cross(p3, p4, p1), cross(p3, p4, p2)
    d3, d4 = cross(p1, p2, p3), cross(p1, p2, p4)
    if ((d1 > 0) != (d2 > 0)) and d1 and d2 and ((d3 > 0) != (d4 > 0)) and d3 and d4:
        return True
    return ((d1 == 0 and on(p3, p4, p1)) or (d2 == 0 and on(p3, p4, p2)) or
            (d3 == 0 and on(p1, p2, p3)) or (d4 == 0 and on(p1, p2, p4)))


def simple(poly):
    n = len(poly)
    if len(set(poly)) != n:
        return False
    for i in range(n):
        if cross(poly[i], poly[(i + 1) % n], poly[(i + 2) % n]) == 0:
            return False
    for i in range(n):
        for j in range(i + 1, n):
            if j == i + 1 or (i == 0 and j == n - 1):
                continue
            if seg_inter(poly[i], poly[(i + 1) % n], poly[j], poly[(j + 1) % n]):
                return False
    return True


def random_polygon(n, R):
    """Star-shaped polygon around a random centre: sort random points by angle."""
    while True:
        cx, cy = r.uniform(-R / 2, R / 2), r.uniform(-R / 2, R / 2)
        pts = list({(r.randint(-R, R), r.randint(-R, R)) for _ in range(n)})
        if len(pts) < 3:
            continue
        pts.sort(key=lambda p: math.atan2(p[1] - cy, p[0] - cx))
        if r.random() < 0.5:
            pts.reverse()
        k = r.randrange(len(pts))
        pts = pts[k:] + pts[:k]
        if simple(pts):
            return pts


def boundary_point(poly):
    """A lattice point on an edge (or a vertex)."""
    i = r.randrange(len(poly))
    a, b = poly[i], poly[(i + 1) % len(poly)]
    g = math.gcd(abs(b[0] - a[0]), abs(b[1] - a[1]))
    t = r.randint(0, g)
    return a[0] + (b[0] - a[0]) // g * t, a[1] + (b[1] - a[1]) // g * t


def query(poly, R):
    x, y = _query(poly, R)
    return max(-C, min(C, x)), max(-C, min(C, y))


def _query(poly, R):
    k = r.random()
    if k < 0.25:
        return r.choice(poly)
    if k < 0.45:
        return boundary_point(poly)
    if k < 0.7:  # same y as some vertex: classic ray-casting trap
        y = r.choice(poly)[1]
        return r.randint(-R - 1, R + 1), y
    return r.randint(-R - 1, R + 1), r.randint(-R - 1, R + 1)


def big_polygon(n):
    """Strictly increasing angle around the origin with distinct directions."""
    dirs = {}
    while len(dirs) < n * 1.2:
        x, y = r.randint(-C, C), r.randint(-C, C)
        if x == 0 and y == 0:
            continue
        g = math.gcd(abs(x), abs(y))
        key = (x // g, y // g)
        if key not in dirs:
            dirs[key] = (x, y)
    pts = sorted(dirs.values(), key=lambda p: math.atan2(p[1], p[0]))
    while True:
        m = len(pts)
        pts = [pts[i] for i in range(m)
               if cross(pts[i - 1], pts[i], pts[(i + 1) % m]) != 0]
        if len(pts) == m and m <= n:
            break
        if len(pts) > n:  # drop random vertices (keeps angular gaps small), then recheck
            keep = sorted(r.sample(range(len(pts)), n))
            pts = [pts[i] for i in keep]
    return pts


if mode == "small":
    R = r.choice([2, 3, 5])
    poly = random_polygon(r.randint(3, 7), R)
    px, py = query(poly, R)
elif mode == "edge":
    R = r.choice([3, 10, C])
    poly = random_polygon(r.randint(3, 12), R)
    if R == C and r.random() < 0.5:
        poly = [(-C, -C), (C, -C), (C, C), (-C, C)]
    px, py = query(poly, R)
else:
    poly = big_polygon(90000)
    px, py = r.choice([(0, 0), boundary_point(poly), r.choice(poly), (C, C), (1, 0)])

out = [f"{len(poly)} {px} {py}"] + [f"{x} {y}" for x, y in poly]
sys.stdout.write("\n".join(out) + "\n")
