from __future__ import annotations

import random
import re
from collections.abc import Callable


def minimize(raw: str, preserves_failure: Callable[[str], bool], budget: int, seed: int) -> tuple[str, int]:
    from hypothesis import Phase, find, settings, strategies as st
    from hypothesis.errors import NoSuchExample

    # Keep the declared layout, simplify integer literals and drop complete rows.
    # The task validator decides which structural changes are actually legal.
    tokens = list(re.finditer(r"(?<!\S)[+-]?[0-9]{1,18}(?=\s|$)", raw))
    lines = raw.splitlines(keepends=True)
    if len(tokens) > 128 or len(lines) > 128:
        return raw, 0
    choices = []
    for token in tokens:
        value = int(token[0])
        sign = -1 if value < 0 else 1
        proposed = sorted({token[0], str(value // 2), str(sign * (abs(value) // 10)), str(sign), "0"},
                          key=lambda s: (len(s), abs(int(s)), s))
        choices.append(st.sampled_from(proposed))

    def substitute(values: tuple[str, ...]) -> str:
        parts, end = [], 0
        for token, value in zip(tokens, values):
            parts.extend((raw[end:token.start()], value))
            end = token.end()
        parts.append(raw[end:])
        return "".join(parts)

    alternatives = []
    if choices:
        alternatives.append(st.tuples(*choices).map(substitute))
    if len(lines) > 1:
        alternatives.append(st.lists(st.integers(1, len(lines) - 1), unique=True).map(
            lambda indices: lines[0] + "".join(lines[i] for i in sorted(indices))))
    if not alternatives:
        return raw, 0

    cache = {raw: False}
    best = raw
    probes = 0

    def acceptable(candidate: str) -> bool:
        nonlocal best, probes
        if candidate in cache:
            return cache[candidate]
        if probes >= budget or len(candidate.encode()) >= len(raw.encode()):
            return False
        probes += 1
        cache[candidate] = preserves_failure(candidate)
        if cache[candidate] and len(candidate.encode()) < len(best.encode()):
            best = candidate
        return cache[candidate]

    try:
        find(st.one_of(*alternatives), acceptable,
             settings=settings(max_examples=max(10, budget), deadline=None, database=None,
                               phases=(Phase.generate, Phase.shrink)),
             random=random.Random(seed))
    except NoSuchExample:
        pass
    return best, probes
