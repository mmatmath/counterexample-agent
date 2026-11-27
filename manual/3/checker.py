"""Simulate the key presses of every block: each block must end on a_i,
have exactly L presses, and L must equal the reference (optimal) L."""
import sys


def fail(msg):
    print(msg, file=sys.stderr)
    sys.exit(1)


inp = open(sys.argv[1], encoding="ascii").read().split()
n = int(inp[0])
names = inp[1:n + 1]
k = int(inp[n + 1])
targets = [int(x) - 1 for x in inp[n + 2:n + 2 + k]]


def ref_lengths(tokens):
    res, i = [], 0
    for _ in range(k):
        L = int(tokens[i])
        res.append(L)
        i += 1 + L
    return res


ref = ref_lengths(open(sys.argv[3], encoding="ascii", errors="replace").read().split())
out = open(sys.argv[2], encoding="ascii", errors="replace").read().split()

pos, cur = 0, 0
for b in range(k):
    if pos >= len(out):
        fail(f"block {b + 1}: output ended")
    try:
        L = int(out[pos])
    except ValueError:
        fail(f"block {b + 1}: bad L {out[pos][:20]!r}")
    pos += 1
    if L < 0 or pos + L > len(out):
        fail(f"block {b + 1}: L={L} but not enough lines")
    keys = out[pos:pos + L]
    pos += L
    if L != ref[b]:
        fail(f"block {b + 1}: L={L}, optimum is {ref[b]}")
    j = 0
    while j < L:
        key = keys[j]
        if key == "down":
            cur = (cur + 1) % n
            j += 1
        elif key == "up":
            cur = (cur - 1) % n
            j += 1
        elif key == "Alt":
            j += 1
            seq = []
            while j < L and len(keys[j]) == 1 and "a" <= keys[j] <= "z":
                seq.append(keys[j])
                j += 1
            s = "".join(seq)
            if not names[cur].startswith(s):
                for d in range(1, n):
                    if names[(cur + d) % n].startswith(s):
                        cur = (cur + d) % n
                        break
        else:
            fail(f"block {b + 1}: unexpected key {key[:20]!r}")
    if cur != targets[b]:
        fail(f"block {b + 1}: cursor on file {cur + 1}, expected {targets[b] + 1}")
if pos != len(out):
    fail("extra output after the last block")
