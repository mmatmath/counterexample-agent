"""Compose row, record, vector, matrix, string, and graph skills."""

import re
from operator import eq, ge, gt, le, lt, ne

from . import fields, graph


OPERATORS = {"<": lt, "<=": le, "==": eq, "!=": ne, ">=": ge, ">": gt}
NAME = re.compile(r"[a-zA-Z][a-zA-Z0-9_]{0,30}")


def check_plan(plan):
    if not isinstance(plan, dict) or set(plan) - {"answer", "blocks", "relations"}:
        raise ValueError("Invalid schema keys")
    if plan.get("answer") not in ("integer", "tokens", "checker"):
        raise ValueError("Specify integer, tokens, or checker output")
    blocks = plan.get("blocks")
    if not isinstance(blocks, list) or not 1 <= len(blocks) <= 16:
        raise ValueError("Expected 1–16 input blocks")
    names = set()

    def expression(value):
        if type(value) is int and abs(value) <= 10**100:
            return
        if isinstance(value, str) and value in names:
            return
        raise ValueError("Invalid bound or unknown field reference")

    for block in blocks:
        if not isinstance(block, dict):
            raise ValueError("Expected a block object")
        if "vertices" in block:
            if set(block) - {"vertices", "edges", "tree", "connected", "parallel"}:
                raise ValueError("Unsupported graph property")
            for flag in ("tree", "connected", "parallel"):
                if flag in block and type(block[flag]) is not bool:
                    raise ValueError("Expected a boolean graph property")
            expression(block["vertices"])
            if block.get("tree"):
                if "edges" in block or block.get("parallel"):
                    raise ValueError("Tree edge count and uniqueness are implicit")
            else:
                expression(block.get("edges"))
            continue

        if set(block) - {"rows", "width", "fields", "item", "unique", "sorted"}:
            raise ValueError("Unsupported block property")
        repeated = "item" in block
        if repeated == ("fields" in block):
            raise ValueError("Specify either fields or item")
        expression(block.get("rows", 1))
        if repeated:
            expression(block.get("width"))
        elif set(block) & {"width", "unique", "sorted"}:
            raise ValueError("width, unique and sorted apply to item blocks")
        for flag in ("unique", "sorted"):
            if flag in block and type(block[flag]) is not bool:
                raise ValueError("Expected a boolean block property")
        columns = [block["item"]] if repeated else block["fields"]
        if not isinstance(columns, list) or not 1 <= len(columns) <= 32:
            raise ValueError("Expected 1–32 field definitions")
        for field in columns:
            if not isinstance(field, dict):
                raise ValueError("Expected a field object")
            kind = "int" if "int" in field else "str"
            allowed = {kind, "name"} if kind == "int" else {kind, "alphabet"}
            span = field.get(kind)
            if set(field) - allowed or not isinstance(span, list) or len(span) != 2:
                raise ValueError("Invalid integer or string field")
            for value in span:
                expression(value)
            if kind == "str":
                alphabet = field.get("alphabet")
                if not isinstance(alphabet, str) or not alphabet or any(c.isspace() for c in alphabet):
                    raise ValueError("String alphabet must contain non-whitespace characters")
            if "name" in field:
                name = field["name"]
                if repeated or block.get("rows", 1) != 1 or not isinstance(name, str) or not NAME.fullmatch(name) or name in names:
                    raise ValueError("Named fields belong in a single header row and must be unique")
                names.add(name)

    relations = plan.get("relations", [])
    if not isinstance(relations, list):
        raise ValueError("relations must be a list")
    for relation in relations:
        if not isinstance(relation, list) or len(relation) != 3 or relation[1] not in tuple(OPERATORS):
            raise ValueError("Unsupported relation")
        expression(relation[0])
        expression(relation[2])
    return plan


def dimensions(block, names):
    if "vertices" in block:
        return graph.dimensions(block, names)[1], [None, None]
    count = fields.resolve(block.get("rows", 1), names)
    if "item" not in block:
        return count, block["fields"]
    width = fields.resolve(block["width"], names)
    if width < 1 or width > 100_000:
        raise ValueError("Unsupported row width")
    return count, [block["item"]] * width


def validate(plan, data):
    names = {}
    # Match by tokens so whitespace in statement examples can differ from generated inputs.
    tokens = iter(data.decode("utf-8").split())
    for block in plan["blocks"]:
        count, columns = dimensions(block, names)
        if count < 0 or count * len(columns) > 100_000:
            raise ValueError("Block exceeds the local validation limit")
        if "vertices" in block:
            graph.validate(block, names, [[next(tokens), next(tokens)] for _ in range(count)])
            continue
        for _ in range(count):
            row = [fields.read(field, next(tokens), names) for field in columns]
            if block.get("unique") and len(set(row)) != len(row):
                raise ValueError("Repeated item")
            if block.get("sorted") and row != sorted(row):
                raise ValueError("Unsorted row")
    if next(tokens, None) is not None:
        raise ValueError("Extra input tokens")
    for a, op, b in plan.get("relations", []):
        if not OPERATORS[op](fields.resolve(a, names), fields.resolve(b, names)):
            raise ValueError("Input relation failed")


def generate(plan, rng, attempts):
    size_names = {
        value for block in plan["blocks"]
        for key in ("rows", "width", "vertices", "edges")
        if isinstance(value := block.get(key), str)
    }
    for attempt in range(attempts):
        mode = ("min", "max", "near", "random")[attempt] if attempt < 4 else rng.choice(("near", "random"))
        names = {}
        lines = []
        cells = 0
        try:
            for block in plan["blocks"]:
                count, columns = dimensions(block, names)
                cells += count * len(columns)
                if count < 0 or cells > 4096:
                    raise ValueError("Case exceeds the local generation limit")
                if "vertices" in block:
                    lines.extend(" ".join(row) for row in graph.generate(block, names, rng, mode))
                    continue
                for _ in range(count):
                    row = []
                    for field in columns:
                        cell = fields.generate(field, names, rng, mode, field.get("name") in size_names)
                        if block.get("unique"):
                            for _ in range(12):
                                if cell not in row:
                                    break
                                cell = fields.generate(field, names, rng, "random")
                            if cell in row:
                                raise ValueError("Could not form a unique row")
                        if "name" in field:
                            names[field["name"]] = int(cell)
                        row.append(cell)
                    if block.get("sorted"):
                        row.sort(key=int if "int" in columns[0] else str)
                    lines.append(" ".join(row))
            data = ("\n".join(lines) + "\n").encode()
            if len(data) > 65_536:
                continue
            validate(plan, data)
        except (ValueError, StopIteration):
            continue
        yield data
