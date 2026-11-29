"""Shared token operations for contest input data."""
import random
import re

NUM = re.compile(rb"-?\d+")


def mutate(inp: bytes, rnd: random.Random, big=False):
    """Token-level mutation keeping the layout: change one or a few integers. The validator filters the rest."""
    b = inp
    for _ in range(rnd.randint(1, 3)):
        toks = list(NUM.finditer(b))
        if not toks:
            return b
        m = rnd.choice(toks)
        v = int(m.group())
        choices = [v + 1, v - 1, v * 2, v // 2, 0, 1, -v, v + rnd.randint(-5, 5)]
        if big:
            choices += [10 ** 9, 10 ** 9 - 1, 10 ** 5, 2 ** 31 - 1, 10 ** 18]
        b = b[:m.start()] + str(rnd.choice(choices)).encode() + b[m.end():]
    return b


def raw_vocabulary(seeds, extra):
    observed = {int(m.group()) for seed in seeds for m in NUM.finditer(seed)}
    near = {v + d for v in observed for d in (-1, 0, 1)}
    special = {2**31 - 1, 2**31, 2**32, 2**53 + 1, 2**63 - 1, 10**9 + 7, 10**18}
    return sorted(near | set(range(7)) | special | set(extra))


def _draw_raw(v, rnd, vocab, lengths):
    x = rnd.random()
    if x < 0.04:
        L = rnd.choice(lengths + [2 * len(str(abs(v))) + 1])
        return int(str(rnd.randint(1, 9)) + "".join(rnd.choice("0123456789") for _ in range(L - 1)))
    if x < 0.45:
        return rnd.randint(1, 5)
    if x < 0.6:
        return rnd.choice(vocab)
    if x < 0.75:
        return v + rnd.choice((-1, 1))
    if x < 0.85:
        return rnd.randint(0, max(2, 2 * abs(v)))
    return v


def mutate_raw(b, rnd, vocab, lengths):
    toks = list(NUM.finditer(b))
    p = rnd.choice((0.2, 0.5, 1.0))
    out, last = [], 0
    changed = False
    for m in toks:
        v = int(m.group())
        nv = _draw_raw(v, rnd, vocab, lengths) if rnd.random() < p else v
        changed |= nv != v
        out.append(b[last:m.start()] + str(nv).encode())
        last = m.end()
    out.append(b[last:])
    res = b"".join(out)
    if len(toks) >= 2 and rnd.random() < 0.34:
        # relations between fields: copy one field's value (or +-1) into another field
        t2 = list(NUM.finditer(res))
        if len(t2) >= 2:
            k = rnd.randint(1, 3)
            for _ in range(k):
                t2 = list(NUM.finditer(res))
                src, dst = rnd.sample(range(len(t2)), 2)
                if rnd.random() < 0.5:     # prefer nearby fields (same line / record)
                    dst = min(len(t2) - 1, max(0, src + rnd.choice((-2, -1, 1, 2))))
                    if dst == src:
                        continue
                v = int(t2[src].group()) + rnd.choice((0, 0, 0, -1, 1))
                m = t2[dst]
                res = res[:m.start()] + str(v).encode() + res[m.end():]
            changed = changed or res != b
    return res if changed and res != b else None
