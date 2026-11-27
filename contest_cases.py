"""Small deterministic input families for the ten tasks in problems.zip."""

from itertools import combinations, count, product
from random import Random


def line(values):
    return " ".join(map(str, values)) + "\n"


def rows(records):
    return "".join(map(line, records))


def ambulance(rng):
    for case in product((1, 2, 11), (1, 3), (1, 5), (1, 2), (1, 3)):
        yield line(case)
    while True:
        floors, per_floor, entrance = (rng.randint(1, 20) for _ in range(3))
        floor = rng.randint(1, floors)
        known = ((entrance - 1) * floors + floor - 1) * per_floor + rng.randint(1, per_floor)
        yield line((rng.randint(1, 15_000), floors, known, entrance, floor))


def euclid(rng):
    values = (1, 2, 3, 4, 12, 46_340, 46_341, 999_999_999, 10**9)
    for a in values:
        for b in (a, 1, 2, max(1, a - 1)):
            yield f"{a}\n{b}\n"
            yield f"{b}\n{a}\n"
    while True:
        a, b = (rng.randint(1, 10**9) for _ in range(2))
        yield f"{a}\n{b}\n"


def file_manager(rng):
    short_names = [chr(97 + i) for i in range(20)]
    related_names = list("abcde") + [a + b for a, b in product("abcde", repeat=2)]
    for index in count():
        size = 1 + index % 20
        names = rng.sample(short_names if index % 2 else related_names, size)
        targets = [1, size, rng.randint(1, size), 1]
        yield line((size,)) + "\n".join(names) + "\n4\n" + line(targets)


def knapsack(rng):
    for size, capacity, weight in product((1, 2, 3), (1, 2, 4), (1, 2, 4)):
        for values in (tuple(range(1, size + 1)), tuple(range(size, 0, -1))):
            yield line((size, capacity)) + line([weight] * size) + line(values)
    while True:
        size = rng.randint(1, 7)
        weights = [rng.randint(1, 6) for _ in range(size)]
        values = [rng.randint(1, 10) for _ in range(size)]
        yield line((size, rng.randint(1, 12))) + line(weights) + line(values)


def ticket_offices(rng):
    times = (0, 1, 60, 12 * 60, 23 * 60 + 59)
    schedules = list(product(times, repeat=2))
    for start, end in schedules:
        cases = [[(start, end)], [(start, end), (end, start)]]
        cases.append([(start, end), (start, start), rng.choice(schedules)])
        for case in cases:
            yield line((len(case),)) + rows(
                (*divmod(a, 60), *divmod(b, 60)) for a, b in case
            )


def internet(rng):
    for target, length in product((1, 2, 3, 7, 10**9), (1, 2, 5, 10**9)):
        yield f"{target}\n" + line([length] * 31)
        yield f"{target}\n" + line([1, length, 1, length] + [1] * 27)
    while True:
        duration = [rng.choice((1, 2, 3, 7, 20, 100)) for _ in range(31)]
        yield f"{rng.randint(1, 1000)}\n" + line(duration)


def tournament(rng):
    def score_table(size, points_for_first):
        scores = [0] * size
        for a, b in combinations(range(size), 2):
            points = rng.randrange(3) if points_for_first is None else points_for_first
            scores[a] += points
            scores[b] += 2 - points
        return f"{size}\n" + line(sorted(scores, reverse=True))

    for size, result in product((1, 2, 3, 4, 5, 8, 16, 100), (0, 1, None)):
        yield score_table(size, result)
    while True:
        yield score_table(rng.randint(3, 12), None)


def graphs(rng):
    for size in range(2, 11):
        chain = [(i, i + 1) for i in range(1, size)]
        star = [(1, i) for i in range(2, size + 1)]
        endpoints = (1, size)
        for edges in (chain, star, chain * 2, chain + [(1, size)]):
            yield line((size, len(edges))) + rows(edges) + line(endpoints)
    while True:
        size = rng.randint(2, 12)
        edges = [(i, rng.randrange(1, i)) for i in range(2, size + 1)]
        edges += [tuple(rng.sample(range(1, size + 1), 2)) for _ in range(size)]
        rng.shuffle(edges)
        yield line((size, len(edges))) + rows(edges) + line(rng.sample(range(1, size + 1), 2))


def fibonacci(rng):
    a, b = 1, 2
    for index in range(1, 240):
        if index < 12 or index % 13 == 0:
            values = (a, a + 1, -a, a)
            yield str(len(values)) + "\n" + rows((n,) for n in values)
        a, b = b, a + b
    while True:
        values = [rng.randint(-10**18, 10**18) for _ in range(12)]
        yield str(len(values)) + "\n" + rows((n,) for n in values)


def polygon(rng):
    shapes = (
        ((0, 0), (4, 0), (4, 4), (0, 4)),
        ((0, 0), (4, 0), (0, 4)),
        ((0, 0), (4, 0), (4, 4), (2, 2), (0, 4)),
        ((-10_000, -10_000), (10_000, -10_000), (10_000, 10_000), (-10_000, 10_000)),
    )
    points = ((2, 1), (4, 4), (0, 0), (4, 2), (2, 3), (5, 0), (1, 3), (-1, -1))
    for point, shape in product(points, shapes):
        if rng.randrange(2):
            shape = shape[::-1]
        yield line((len(shape), *point)) + rows(shape)
    while True:
        offset = rng.randint(-100, 100)
        x, y = (rng.randint(-2, 6) for _ in range(2))
        shape = [(a + offset, b + offset) for a, b in shapes[rng.randrange(3)]]
        yield line((len(shape), x + offset, y + offset)) + rows(shape)


GENERATORS = {
    1: ambulance, 2: euclid, 3: file_manager, 4: knapsack, 5: ticket_offices,
    6: internet, 7: tournament, 8: graphs, 9: fibonacci, 10: polygon,
}
