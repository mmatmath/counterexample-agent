import random
import sys

seed, mode = int(sys.argv[1]), sys.argv[2]
r = random.Random(seed)
L = 10**9

fib = [1, 1]
while fib[-1] <= L:
    fib.append(fib[-1] + fib[-2])
fib = [f for f in fib if f <= L]

if mode == "small":
    a, b = r.randint(1, 30), r.randint(1, 30)
    if r.random() < 0.2:
        b = a
    if r.random() < 0.2:
        b = a * r.randint(1, 5)
        if b > 30:
            b = a
elif mode == "edge":
    k = r.randrange(7)
    if k == 0:
        a = b = r.choice([1, L, r.randint(1, L)])
    elif k == 1:
        a, b = r.choice([(1, L), (L, 1), (L, L - 1), (L - 1, L)])
    elif k == 2:
        i = r.randrange(1, len(fib) - 1)
        a, b = fib[i], fib[i + 1]
        if r.random() < 0.5:
            a, b = b, a
    elif k == 3:
        g = r.randint(1, 1000)
        a, b = g * r.randint(1, L // g), g * r.randint(1, L // g)
    elif k == 4:
        a = r.randint(1, 1000)
        b = a * r.randint(1, L // a)
        if r.random() < 0.5:
            a, b = b, a
    elif k == 5:
        a, b = r.randint(1, L), r.randint(1, L)
    else:
        a, b = 2 ** r.randint(0, 29), 2 ** r.randint(0, 29)
else:  # max: slow-convergence pairs
    a, b = r.choice([(L, 1), (1, L), (fib[-1], fib[-2]), (L, L - 1), (999999999, 1000000000)])

print(a)
print(b)
