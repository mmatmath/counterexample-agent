"""Strict validator: N >= 3, simple polygon, no repeated vertices,
no three consecutive collinear vertices, |coord| <= 1e4.
Exact O(N^2) simplicity check for N <= 400; for larger N the polygon must be
strictly star-shaped (angles strictly monotone, one full turn) around the
origin or the vertex centroid, which implies simplicity."""
import math
import re
import sys

C = 10**4
INT = re.compile(r"-?(0|[1-9][0-9]*)")


def fail(m):
    sys.exit(m)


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


def star_around(poly, cx, cy):
    n = len(poly)
    sign = 0
    total = 0.0
    for i in range(n):
        ax, ay = poly[i][0] - cx, poly[i][1] - cy
        bx, by = poly[(i + 1) % n][0] - cx, poly[(i + 1) % n][1] - cy
        cr = ax * by - ay * bx
        if cr == 0:
            return False
        s = 1 if cr > 0 else -1
        if sign == 0:
            sign = s
        elif s != sign:
            return False
        total += math.atan2(cr, ax * bx + ay * by)
    return abs(abs(total) - 2 * math.pi) < 1e-6


def nums(line, cnt):
    p = line.split(" ")
    if len(p) != cnt or not all(INT.fullmatch(x) for x in p) or any(x == "-0" for x in p):
        fail(f"bad line {line[:50]!r}")
    return [int(x) for x in p]


data = sys.stdin.buffer.read().decode("ascii")
lines = data.split("\n")
if lines and lines[-1] == "":
    lines.pop()
n, px, py = nums(lines[0], 3)
if not 3 <= n <= 90000:
    fail("N out of the strict range [3, 90000]")
if abs(px) > C or abs(py) > C:
    fail("point out of range")
if len(lines) != n + 1:
    fail(f"expected {n + 1} lines, got {len(lines)}")
poly = [tuple(nums(ln, 2)) for ln in lines[1:]]
if any(abs(x) > C or abs(y) > C for x, y in poly):
    fail("vertex out of range")
if len(set(poly)) != n:
    fail("repeated vertex")
for i in range(n):
    if cross(poly[i], poly[(i + 1) % n], poly[(i + 2) % n]) == 0:
        fail(f"three consecutive collinear vertices at {i + 1}")
if n <= 400:
    for i in range(n):
        for j in range(i + 2, n):
            if i == 0 and j == n - 1:
                continue
            if seg_inter(poly[i], poly[(i + 1) % n], poly[j], poly[(j + 1) % n]):
                fail(f"edges {i + 1} and {j + 1} intersect")
else:
    cx = sum(x for x, _ in poly) / n
    cy = sum(y for _, y in poly) / n
    if not (star_around(poly, 0, 0) or star_around(poly, cx, cy)):
        fail("large polygon is not verifiably simple (not star-shaped around origin/centroid)")
