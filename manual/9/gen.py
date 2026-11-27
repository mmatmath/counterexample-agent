import random
import sys

sys.set_int_max_str_digits(0)
seed, mode = int(sys.argv[1]), sys.argv[2]
r = random.Random(seed)

LIM = 10**5000  # numbers must have at most 5000 digits
fib = [1, 1]
while fib[-1] + fib[-2] < LIM:
    fib.append(fib[-1] + fib[-2])
MODS = [10**9 + 7, 998244353, 10**9 + 9, 2**32, 2**64, 2**61 - 1, 10**18 + 9, 10**9]


def near(f):
    return max(1, f + r.choice([-2, -1, 1, 2]))


def value(kind_hi):
    k = r.randrange(6)
    i = r.randrange(min(kind_hi, len(fib)))
    if k <= 1:
        return fib[i]
    if k == 2:
        return near(fib[i])
    if k == 3:
        return fib[i] + r.choice(MODS) * r.randint(1, 3)
    if k == 4:  # just beyond float precision
        j = r.randrange(70, min(300, len(fib)))
        return r.choice([fib[j], near(fib[j])])
    return r.randint(1, 10 ** r.randint(1, 30))


def emit(nums):
    s = [str(len(nums))] + [str(x) for x in nums]
    sys.stdout.write("\n".join(s) + "\n")


if mode == "small":
    n = r.randint(1, 8)
    nums = [r.choice([r.randint(1, 30), value(40)]) for _ in range(n)]
elif mode == "edge":
    n = r.randint(1, 20)
    nums = [value(len(fib)) for _ in range(n)]
    nums = [x for x in nums if x < LIM] or [1]
else:  # max: stay under 1,000,000 bytes total
    k = seed % 3
    if k == 0:  # many small numbers
        n = 99000
        nums = [r.choice([fib[r.randrange(45)], r.randint(1, 10**9)]) for _ in range(n)]
    elif k == 1:  # ~190 numbers of up to 5000 digits
        big = [f for f in fib if f > 10**4000]
        nums = [r.choice([r.choice(big), near(r.choice(big))]) for _ in range(190)]
    else:
        nums = [1] * 490000
    emit(nums)
    sys.exit(0)
emit(nums)
