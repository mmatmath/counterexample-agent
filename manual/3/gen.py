import random
import sys

seed, mode = int(sys.argv[1]), sys.argv[2]
r = random.Random(seed)


def names(n, alphabet, lmin, lmax, prefix=""):
    out = set()
    tries = 0
    while len(out) < n and tries < 100000:
        tries += 1
        out.add(prefix + "".join(r.choice(alphabet) for _ in range(r.randint(lmin, lmax))))
    out = list(out)
    r.shuffle(out)
    return out


if mode == "small":
    n = r.randint(1, 7)
    nm = names(n, r.choice(["ab", "abc", "a"]), 1, 4)
    n = len(nm)
    k = r.randint(1, 10)
    a = [r.randint(1, n) for _ in range(k)]
elif mode == "edge":
    kind = r.randrange(4)
    if kind == 0:  # prefix chain: a, aa, aaa, ...
        n = r.randint(1, 12)
        nm = ["a" * (i + 1) for i in range(n)]
        r.shuffle(nm)
    elif kind == 1:
        nm = names(r.randint(2, 30), "ab", 1, 6)
    elif kind == 2:  # long shared prefixes
        nm = names(r.randint(2, 20), "ab", 1, 3, prefix="a" * r.randint(1, 30))
    else:
        nm = names(r.randint(1, 50), "abcdefghijklmnopqrstuvwxyz", 1, 3)
    n = len(nm)
    k = r.choice([1, 10, r.randint(1, 10)])
    a = [r.randint(1, n) for _ in range(k)]
else:  # max: N = 1000, names up to 2000 characters, long common prefixes
    kind = seed % 3
    if kind == 0:
        nm = names(1000, "ab", 5, 10, prefix="a" * 1990)
    elif kind == 1:
        nm = names(1000, "abcdefghijklmnopqrstuvwxyz", 1990, 2000)
    else:
        nm = list({"a" * i + "b" * (2000 - i) for i in range(1, 1001)})
        r.shuffle(nm)
    n = len(nm)
    a = [r.randint(1, n) for _ in range(10)]

out = [str(n)] + nm + [str(len(a)), " ".join(map(str, a))]
sys.stdout.write("\n".join(out) + "\n")
