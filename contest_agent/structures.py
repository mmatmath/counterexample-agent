from __future__ import annotations

import random
import re
from dataclasses import dataclass
from itertools import product


NUMBER = re.compile(r"[0-9]{1,9}")
WORD = re.compile(r"[a-z]+")
CONNECTED_GRAPH = re.compile(
    r"connected undirected graph|undirected connected graph|undirected graph[^.\n]{0,100}\b(?:is|must be) connected"
    r"|неориентированн\w*\s+связн\w*\s+граф", re.IGNORECASE)
DISTINCT_WORDS = re.compile(
    r"(?:all (?:file )?names are (?:distinct|unique)|all (?:strings|words) are (?:distinct|unique)"
    r"|все (?:имена файлов|имена|слова|строки) различны)", re.IGNORECASE)
CPU_LIMIT = re.compile(r"(?m)^.{0,90}(?:лимит|time limit).{0,90}?\b(\d+(?:[.,]\d+)?)\s*"
                       r"(?:секунд\w*|seconds?|s)\s*(?:of\s+)?CPU\b", re.IGNORECASE)


def declared_cpu_limit(statement: str) -> float | None:
    match = CPU_LIMIT.search(statement)
    if match:
        seconds = float(match[1].replace(",", "."))
        return seconds if 0 < seconds <= 3600 else None
    return None


@dataclass(frozen=True)
class Structure:
    kind: str

    def rejection(self, raw: str) -> str | None:
        rows = raw.strip().splitlines()
        if self.kind == "connected_graph":
            return graph_rejection(rows)
        return word_query_rejection(rows)

    def candidates(self, seed: int):
        if self.kind == "connected_graph":
            return graph_candidates(seed)
        return word_candidates(seed)


def infer_structure(statement: str, samples: tuple[tuple[str, str], ...]) -> Structure | None:
    if not samples:
        return None
    for pattern, kind in ((CONNECTED_GRAPH, "connected_graph"), (DISTINCT_WORDS, "distinct_word_queries")):
        if pattern.search(statement):
            structure = Structure(kind)
            if all(structure.rejection(raw) is None for raw, _ in samples):
                return structure
    return None


def decimal_row(row: str, width: int) -> list[int] | None:
    words = row.split()
    if len(words) != width or not all(NUMBER.fullmatch(word) for word in words):
        return None
    return list(map(int, words))


def graph_rejection(rows: list[str]) -> str | None:
    header = decimal_row(rows[0], 2) if rows else None
    if header is None:
        return "expected a vertex and an edge count"
    n, m = header
    if not 1 <= n <= m + 1 or len(rows) != m + 2:
        return "edge count or connectivity bound violated"
    ends = decimal_row(rows[-1], 2)
    if not vertex_pair(ends, n):
        return "invalid graph query vertices"
    parent = list(range(n + 1))
    weight = [1] * (n + 1)
    components = n

    def root(u):
        while parent[u] != u:
            parent[u] = parent[parent[u]]
            u = parent[u]
        return u

    for row in rows[1:-1]:
        edge = decimal_row(row, 2)
        if not vertex_pair(edge, n):
            return "invalid graph edge"
        a, b = map(root, edge)
        if a != b:
            if weight[a] < weight[b]:
                a, b = b, a
            parent[b] = a
            weight[a] += weight[b]
            components -= 1
    return None if components == 1 else "graph must be connected"


def vertex_pair(pair: list[int] | None, n: int) -> bool:
    return bool(pair and all(1 <= v <= n for v in pair))


def word_query_rejection(rows: list[str]) -> str | None:
    header = decimal_row(rows[0], 1) if rows else None
    if not header or not 1 <= header[0] == len(rows) - 3:
        return "word count does not match the input"
    n = header[0]
    words = rows[1:n + 1]
    if not all(WORD.fullmatch(word) for word in words) or len(set(words)) != n:
        return "expected distinct lowercase words"
    count = decimal_row(rows[-2], 1)
    queries = decimal_row(rows[-1], count[0]) if count and count[0] else None
    return None if queries and all(1 <= target <= n for target in queries) else "invalid word queries"


def graph_candidates(seed: int):
    rng = random.Random(seed)
    for step, n in enumerate((8, 256, 4096, 16384, 100000, 65536, 262144)):
        if step < 4:
            depth = 4 << step
            vertices = 2 * depth + 2
            edges = [(1, 2), (1, 3)]
            for layer in range(depth - 1):
                start = 2 + 2 * layer
                edges.extend(product(range(start, start + 2), range(start + 2, start + 4)))
            edges.extend(((vertices - 2, vertices), (vertices - 1, vertices)))
            yield "layered_paths", graph_text(vertices, edges)
        a = rng.randint(n // 4, n // 2)
        b = min(n, a + max(2, n // 3))
        edges = [(v, v + 1) for v in range(1, n)]
        edges.append((a, b))
        yield "long_sparse_graph", graph_text(n, edges)


def graph_text(n: int, edges: list[tuple[int, int]]) -> str:
    return "".join([f"{n} {len(edges)}\n", *(f"{a} {b}\n" for a, b in edges), f"1 {n}\n"])


def word_candidates(seed: int):
    rng = random.Random(seed)
    shuffled = list(product("abcdefghijklmnopqrstuvwxyz", repeat=3))
    rng.shuffle(shuffled)
    alphabet = "abcdefghijklmnopqrstuvwxyz"
    for width in (2, 3, 4):
        subset = rng.sample(alphabet, width)
        words = ["".join(letters) for length in (1, 2, 3) for letters in product(subset, repeat=length)]
        rng.shuffle(words)
        yield "nested_word_prefixes", word_text(words, rng)
    for n, prefix_length in ((128, 16), (512, 128), (1000, 512), (1000, 1500)):
        prefix = rng.choice(alphabet) * prefix_length
        words = [prefix + "".join(chars) for chars in shuffled[:n]]
        yield "shared_word_prefix", word_text(words, rng)
    for n, length in ((512, 256), (1000, 600), (1000, 1000)):
        words = ["".join(chars + tuple(rng.choices(alphabet, k=length - 3))) for chars in shuffled[:n]]
        rng.shuffle(words)
        yield "diverse_long_words", word_text(words, rng)


def word_text(words: list[str], rng: random.Random) -> str:
    n = len(words)
    queries = [n // 2 + 1, 1, n, *(rng.randint(1, n) for _ in range(7))]
    return "\n".join([str(n), *words, str(len(queries)), " ".join(map(str, queries)), ""])
