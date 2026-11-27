"""Default answer comparison: token-by-token, floats with tolerance."""


def _is_float_tok(t):
    try:
        float(t)
        return True
    except ValueError:
        return False


def same_answer(expected: bytes, got: bytes, eps: float = 1e-6) -> bool:
    a = expected.decode(errors="replace").split()
    b = got.decode(errors="replace").split()
    if len(a) != len(b):
        return False
    for x, y in zip(a, b):
        if x == y:
            continue
        # case-insensitive YES/NO style answers are usually accepted by checkers
        if x.lower() == y.lower() and x.lower() in ("yes", "no"):
            continue
        if ("." in x or "e" in x.lower() or "." in y) and _is_float_tok(x) and _is_float_tok(y):
            fx, fy = float(x), float(y)
            if abs(fx - fy) <= eps * max(1.0, abs(fx)):
                continue
        return False
    return True
