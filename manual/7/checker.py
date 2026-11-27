import sys


def fail(msg):
    print(msg, file=sys.stderr)
    sys.exit(1)


inp = open(sys.argv[1], encoding="ascii").read().split()
k = int(inp[0])
pts = [int(x) for x in inp[1:1 + k]]
out = open(sys.argv[2], encoding="ascii", errors="replace").read().split()
if len(out) != k * k:
    fail(f"expected {k * k} numbers, got {len(out)}")
try:
    d = [[int(out[i * k + j]) for j in range(k)] for i in range(k)]
except ValueError:
    fail("non-integer in output")
for i in range(k):
    if d[i][i] != 0:
        fail(f"diagonal ({i + 1},{i + 1}) is {d[i][i]}")
    for j in range(k):
        if d[i][j] not in (0, 1, 2):
            fail(f"cell ({i + 1},{j + 1}) = {d[i][j]}")
        if i != j and d[i][j] + d[j][i] != 2:
            fail(f"cells ({i + 1},{j + 1}) and ({j + 1},{i + 1}) do not sum to 2")
    if sum(d[i]) != pts[i]:
        fail(f"row {i + 1} sums to {sum(d[i])}, expected {pts[i]}")
