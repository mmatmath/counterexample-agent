from __future__ import annotations

import random
import sys
from collections import deque
from itertools import combinations, product

from .strategy import INTEGER


def block_formats(layout: list, samples: tuple[tuple[str, str], ...]) -> list[str] | None:
    # Infer line breaks from the official inputs. Skip ambiguous repeated blocks.
    styles = [set() for _ in layout]
    for raw, _ in samples:
        lines = iter(line.split() for line in raw.strip().splitlines())
        names = {}
        for index, block in enumerate(layout):
            repeat = block.get("repeat", 1)
            repetitions = names[repeat] if isinstance(repeat, str) else repeat
            fields = block["fields"]
            width = len(fields)
            rows, consumed = [], 0
            while consumed < width * repetitions:
                row = next(lines, None)
                if not row:
                    return None
                rows.append(row)
                consumed += len(row)
            if consumed != width * repetitions:
                return None
            words = [word for row in rows for word in row]
            for field, word in zip(fields, words):
                if "name" in field:
                    names[field["name"]] = int(word)
            if repetitions > 1:
                if len(rows) == 1:
                    styles[index].add("line")
                elif all(len(row) == width for row in rows):
                    styles[index].add("rows")
                else:
                    return None
        if next(lines, None) is not None:
            return None
    formats = []
    for block, seen in zip(layout, styles):
        count = block.get("repeat", 1)
        if len(seen) > 1 or (count != 1 and not seen):
            return None
        formats.append(next(iter(seen), "line"))
    return formats


def layout_candidates(layout: list, formats: list[str]):
    count_names = {block["repeat"] for block in layout if isinstance(block.get("repeat"), str)}

    def choices(field: dict) -> tuple[int, ...]:
        low, high = field["min"], field["max"]
        if field.get("name") in count_names:
            return tuple(n for n in (2, 3, 1, 0, 4) if low <= n <= high)
        return tuple(dict.fromkeys((low, min(high, low + 1), max(low, high - 1), high)))

    def enumerate_blocks(index: int, names: dict, prefix: str):
        if index == len(layout):
            if prefix:
                yield prefix
            return
        block = layout[index]
        repeat = block.get("repeat", 1)
        if isinstance(repeat, str):
            repeat = names[repeat]
        fields = block["fields"]
        width = len(fields)
        if not 0 <= repeat * width <= 12:
            return
        for values in product(*([choices(field) for field in fields] * repeat)):
            env = names | {field["name"]: value for field, value in zip(fields, values) if "name" in field}
            if not values:
                addition = ""
            elif formats[index] == "rows":
                addition = "".join(" ".join(map(str, values[i:i + width])) + "\n"
                                   for i in range(0, len(values), width))
            else:
                addition = " ".join(map(str, values)) + "\n"
            yield from enumerate_blocks(index + 1, env, prefix + addition)

    yield from enumerate_blocks(0, {}, "")


def score_candidates():
    for size in (3, 4, 2, 1):
        matches = tuple(combinations(range(size), 2))
        seen = set()
        for outcomes in product((1, 0, 2), repeat=len(matches)):
            scores = [0] * size
            for (a, b), points in zip(matches, outcomes):
                scores[a] += points
                scores[b] += 2 - points
            order = tuple(sorted(scores, reverse=True))
            if order not in seen:
                seen.add(order)
                yield f"{size}\n" + " ".join(map(str, order)) + "\n"


def candidates(mode: str, layout: list | None, samples: tuple[tuple[str, str], ...]):
    if mode == "score_matrix":
        return score_candidates()
    if layout and samples:
        formats = block_formats(layout, samples)
        if formats is not None:
            return layout_candidates(layout, formats)
    return None


def fixed_vector_candidates(samples: tuple[tuple[str, str], ...], seed: int):
    if not samples:
        return None
    rows = [tuple(row.split() for row in raw.strip().splitlines()) for raw, _ in samples]
    if not all(len(r) == 2 and len(r[0]) == 1 and 4 <= len(r[1]) <= 256 and
               all(len(w) < 20 and INTEGER.fullmatch(w) for row in r for w in row) for r in rows):
        return None
    width = len(rows[0][1])
    if any(len(values) != width or int(header[0]) == width or int(header[0]) <= 0 or
           any(int(word) <= 0 for word in values) for header, values in rows):
        return None
    return varied_vectors(width, seed)


def varied_vectors(width: int, seed: int):
    rng = random.Random(seed)
    for step in range(24):
        base = rng.choice((2, 3, 5, 7, 13, 19))
        values = [rng.choice((1, 2, 3, base, base, base * 2, base * 5)) for _ in range(width)]
        if step % 3 == 2:
            for _ in range(max(1, width // 8)):
                values[rng.randrange(width)] *= rng.choice((100, 10000, 1000000))
        target = base * rng.randint(2, 16) + (step % 3) - 1
        yield "coupled_integer_vector", f"{target}\n" + " ".join(map(str, values)) + "\n"


def replace_field(rows: list[list[str]], i: int, j: int, value: str) -> str:
    row = rows[i][:j] + [value] + rows[i][j + 1:]
    return "\n".join(" ".join(record) for record in (rows[:i] + [row] + rows[i + 1:]))


def integer_properties(rows: list[list[str]], thresholds: list[int]):
    positions = [(i, j) for i, row in enumerate(rows[:8]) for j, value in enumerate(row[:8])
                 if INTEGER.fullmatch(value)]
    # Leave a likely row/item count in place when changing scalar values.
    if (len(rows[0]) == 1 and positions and positions[0] == (0, 0) and len(rows[0][0]) <= 8
            and int(rows[0][0]) in (len(rows) - 1, sum(map(len, rows[1:])))):
        positions.pop(0)
    bounds = [("negative", "-1"), ("float_precision", str(2**53 + 1)),
              ("decimal_digits", "1" + "0" * sys.int_info.default_max_str_digits), ("zero", "0"),
              ("integer_width", str(2**31)), ("integer_width", str(2**63)),
              *(("source_threshold", str(value)) for value in thresholds)]
    for label, value in bounds:
        for i, j in positions[:2]:
            if rows[i][j] != value:
                yield label, replace_field(rows, i, j, value)


def integer_relations(rows: list[list[str]]):
    for i, row in enumerate(rows[:8]):
        values = {j: int(word) for j, word in enumerate(row[:8])
                  if len(word) <= 20 and INTEGER.fullmatch(word)}
        for receiver in reversed(values):
            donors = sorted((j for j in values if j != receiver), key=lambda j: abs(values[receiver] - values[j]))
            for delta in (1, -1, 0):
                for donor in donors:
                    value = values[donor] + delta
                    if value != values[receiver]:
                        yield "field_relation", replace_field(rows, i, receiver, str(value))


def record_relations(rows: list[list[str]]):
    header, *records = rows
    if not records or not 2 <= len(records[0]) < len(header):
        return
    width = len(records[0])
    if header[0] != str(len(records)) or any(len(row) != width for row in records):
        return
    for record in records[:8]:
        if all(INTEGER.fullmatch(word) for word in record) and record != header[-width:]:
            yield "record_alignment", "\n".join(" ".join(row) for row in [header[:-width] + record, *records])


def score_properties(seed: int):
    rng = random.Random(seed)
    for n in (6, 5, 7, 8, 10, 12, 16, 24, 48, 64):
        for outcomes in ((0, 1, 2), (0, 1, 1, 1, 2), (0, 0, 1, 2, 2)):
            scores = [0] * n
            for left, right in combinations(range(n), 2):
                points = rng.choice(outcomes)
                scores[left] += points
                scores[right] += 2 - points
            yield "score_distribution", f"{n}\n" + " ".join(map(str, sorted(scores, reverse=True)))
        for leaders in range(1, min(n, 4)):
            for wins in range(1, leaders + 1):
                scores = [n - 1] * n
                for visitor in range(leaders, n):
                    for shift in range(wins):
                        scores[(visitor + shift) % leaders] += 1
                        scores[visitor] -= 1
                yield "score_clusters", f"{n}\n" + " ".join(map(str, sorted(scores, reverse=True)))


def property_candidates(mode: str, samples: tuple[tuple[str, str], ...], seed: int, thresholds: list[int]):
    if mode == "score_matrix":
        yield from score_properties(seed)
        return
    streams = deque()
    for raw, _ in samples[:4]:
        if not raw.strip() or len(raw) > 8192:
            continue
        rows = [line.split() for line in raw.splitlines()]
        if rows[0] and all(rows):
            streams.extend((record_relations(rows), integer_relations(rows), integer_properties(rows, thresholds)))
    while streams:
        stream = streams.popleft()
        candidate = next(stream, None)
        if candidate is not None:
            yield candidate
            streams.append(stream)
