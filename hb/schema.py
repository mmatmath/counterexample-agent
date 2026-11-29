"""Declarative input layout for enumerating small examples from a contest statement.

Named fields provide bounds and repeat counts for subsequent blocks. Layout checks apply only to the generation
process. Generated inputs still pass through the ordinary input validator and the reference solution.

Schema JSON:
{"blocks": [BLOCK, ...], "sums": [{"field": "n", "max": 200000}]}
BLOCK = {"repeat": 1 | "t" (name of an earlier field) | "n-1" (name +- int),
         "fields": [FIELD, ...]   and/or   "blocks": [BLOCK, ...]}
FIELD = {"name": "n" (optional), "type": "int", "min": int | "name", "max": int | "name"}
      | {"type": "str", "min_len": int | "name", "max_len": int | "name", "alphabet": "a-z" | "01" | "a-zA-Z0-9" | ...}
"""
import itertools
import re
import string

_INT = re.compile(r"[+-]?\d+")
_REF = re.compile(r"^\s*([A-Za-z_]\w*)\s*(?:([+-])\s*(\d+))?\s*$")
MAX_REPEAT = 10 ** 7


class SchemaError(ValueError):
    pass


def _resolve(v, scope):
    if isinstance(v, bool):
        raise SchemaError("bad bound")
    if isinstance(v, int):
        return v
    if isinstance(v, float) and v.is_integer():
        return int(v)
    if isinstance(v, str):
        if _INT.fullmatch(v.strip()):
            return int(v)
        m = _REF.match(v)
        if m and m.group(1) in scope:
            base = scope[m.group(1)]
            return base + (int(m.group(3)) if m.group(2) == "+" else -int(m.group(3)) if m.group(2) else 0)
    raise SchemaError(f"unresolved bound {v!r}")


def _alphabet_re(a):
    a = a or "a-z"
    if not re.fullmatch(r"[A-Za-z0-9 _\-.#*()?!,;:+=/\\[\]<>|&^%$@~'\"]{1,80}", a):
        raise SchemaError("bad alphabet")
    return re.compile("[" + a.replace("\\", "\\\\").replace("]", "\\]") + "]+")


def check(schema, text, *, max_steps=None):
    """None if `text` matches the schema, else the reason."""
    words = text.split()
    pos = [0]
    sums = {}
    steps = 0

    def block(b, scope):
        """Reads one block; names read in a NON-repeated block stay visible to the following blocks (scope is
        updated in place), names inside repeated blocks are local to each repetition."""
        nonlocal steps
        rep = _resolve(b.get("repeat", 1), scope)
        if not 0 <= rep <= MAX_REPEAT:
            return f"repeat count {rep} out of range"
        for _ in range(rep):
            steps += 1 + len(b.get("fields", []))
            if max_steps is not None and steps > max_steps:
                return "schema work limit reached"
            inner = scope if rep == 1 and b.get("repeat", 1) in (1, "1") else dict(scope)
            for f in b.get("fields", []):
                if pos[0] >= len(words):
                    return "input ended too early (fewer tokens than the format requires)"
                w = words[pos[0]]
                pos[0] += 1
                if f.get("type", "int") == "int":
                    if not _INT.fullmatch(w) or len(w) > 400:
                        return f"expected an integer, got {w[:30]!r}"
                    v = int(w)
                    lo, hi = _resolve(f.get("min", -10 ** 18), inner), _resolve(f.get("max", 10 ** 18), inner)
                    if not lo <= v <= hi:
                        return f"value {v} of {f.get('name', 'field')} outside [{lo}, {hi}]"
                    if f.get("name"):
                        inner[f["name"]] = v
                        sums[f["name"]] = sums.get(f["name"], 0) + v
                else:
                    lo, hi = _resolve(f.get("min_len", 1), inner), _resolve(f.get("max_len", 10 ** 7), inner)
                    if not lo <= len(w) <= hi:
                        return f"string length {len(w)} outside [{lo}, {hi}]"
                    if not _alphabet_re(f.get("alphabet")).fullmatch(w):
                        return f"string {w[:30]!r} has characters outside [{f.get('alphabet')}]"
                    if f.get("name"):
                        inner[f["name"] + "_len"] = len(w)
            for sub in b.get("blocks", []):
                r = block(sub, inner)
                if r:
                    return r
        return None

    try:
        top = {}
        for b in schema.get("blocks", []):
            r = block(b, top)
            if r:
                return r
        if pos[0] != len(words):
            return f"{len(words) - pos[0]} extra tokens after the end of the format"
        for s in schema.get("sums", []):
            if sums.get(s["field"], 0) > _resolve(s["max"], {}):
                return f"sum of {s['field']} = {sums.get(s['field'], 0)} exceeds {s['max']}"
    except (SchemaError, KeyError, TypeError, re.error) as e:
        return f"schema error: {e}"
    return None


def well_formed(schema):
    """Light structural check of the JSON the model produced."""
    if not isinstance(schema, dict) or not isinstance(schema.get("blocks"), list) or not schema["blocks"]:
        return False

    sums = schema.get("sums", [])
    if not isinstance(sums, list) or len(sums) > 128:
        return False
    elements = len(sums)

    def ok(b, depth):
        nonlocal elements
        if not isinstance(b, dict) or depth > 6:
            return False
        fields, blocks = b.get("fields", []), b.get("blocks", [])
        if not isinstance(fields, list) or not isinstance(blocks, list) or not (fields or blocks):
            return False
        elements += 1 + len(fields)
        if elements > 128:
            return False
        return all(isinstance(f, dict) for f in fields) and all(ok(s, depth + 1) for s in blocks)

    return all(ok(b, 0) for b in schema["blocks"])


# The schema describes whitespace-delimited tokens. Preserve block boundaries as lines for
# line-oriented solvers, packing a repeated scalar field as one array row.
class _NeedValue(Exception):
    def __init__(self, choices):
        self.choices = choices


class _WorkLimit(Exception):
    pass


def _tiny_values(field, scope):
    kind = field.get("type", "int")
    if kind == "int":
        if "min" not in field or "max" not in field:
            raise SchemaError("enumeration requires finite integer bounds")
        lo, hi = (_resolve(field[k], scope) for k in ("min", "max"))
        if max(lo.bit_length(), hi.bit_length()) > 128 or lo > hi:
            return ()
        if hi - lo > 6:
            center = min(hi, max(lo, 0))
            lo, hi = max(lo, center - 3), min(hi, center + 3)
        return tuple(str(v) for v in sorted(range(lo, hi + 1), key=lambda v: (abs(v), v)))
    if kind != "str" or "max_len" not in field:
        raise SchemaError("enumeration requires a bounded string or integer")
    lo, hi = _resolve(field.get("min_len", 1), scope), _resolve(field["max_len"], scope)
    alphabet = _alphabet_re(field.get("alphabet"))
    printable = string.ascii_letters + string.digits + string.punctuation
    chars = [c for c in printable if alphabet.fullmatch(c)]
    if len(chars) > 3:
        chars = [chars[0], chars[1], chars[-1]]
    return tuple("".join(p) for n in range(max(1, lo), min(3, hi) + 1) for p in itertools.product(chars, repeat=n))


class _TinyPrefix:
    def __init__(self, tokens, tick):
        self.tokens = tokens
        self.pos = 0
        self.rows = []
        self.tick = tick

    def fields(self, fields, scope):
        row = []
        for field in fields:
            self.tick()
            if self.pos == len(self.tokens):
                raise _NeedValue(_tiny_values(field, scope))
            word = self.tokens[self.pos]
            self.pos += 1
            row.append(word)
            name = field.get("name")
            if name:
                if field.get("type", "int") == "int":
                    scope[name] = int(word)
                else:
                    scope[name + "_len"] = len(word)
        return row

    def blocks(self, blocks, scope):
        for block in blocks:
            self.tick()
            rep = block.get("repeat", 1)
            count = _resolve(rep, scope)
            if not 0 <= count <= 4:
                raise SchemaError("repeat outside tiny enumeration range")
            fields, children = block.get("fields", []), block.get("blocks", [])
            packed = []
            for _ in range(count):
                self.tick()
                local = scope if rep in (1, "1") else dict(scope)
                row = self.fields(fields, local)
                if count > 1 and len(fields) == 1 and not children:
                    packed.extend(row)
                elif row:
                    self.rows.append(" ".join(row))
                self.blocks(children, local)
            if packed:
                self.rows.append(" ".join(packed))


def enumerate_inputs(layout, *, max_inputs=128, max_bytes=1024, max_steps=20000):
    """Yield a bounded set of small input files in deterministic order, for generation only."""
    if min(max_inputs, max_bytes, max_steps) <= 0 or not well_formed(layout):
        return
    steps = yielded = 0

    def tick():
        nonlocal steps
        steps += 1
        if steps > max_steps:
            raise _WorkLimit

    pending = [()]
    while pending and yielded < max_inputs:
        tokens = pending.pop()
        prefix = _TinyPrefix(tokens, tick)
        try:
            prefix.blocks(layout["blocks"], {})
            text = "\n".join(prefix.rows) + "\n"
            data = text.encode()
            if prefix.rows and len(data) <= max_bytes and check(layout, text) is None:
                yielded += 1
                yield data
        except _NeedValue as need:
            if len(tokens) < 48:
                pending.extend(tokens + (v,) for v in reversed(need.choices))
        except _WorkLimit:
            return
        except (ValueError, KeyError, TypeError, re.error):
            continue


PROMPT = """Extract the FORMAL INPUT SCHEMA of this competitive programming problem as JSON.

=== STATEMENT ===
{statement}
=== END ===

The input is a sequence of whitespace-separated tokens. Describe it with blocks:
{{"blocks": [BLOCK, ...], "sums": [{{"field": "n", "max": 200000}}]}}
BLOCK = {{"repeat": 1 or the name of an EARLIER integer field (e.g. "t", "n", "m") or "n-1",
          "fields": [FIELD, ...], "blocks": [nested BLOCK, ...]}}
FIELD = {{"name": "n", "type": "int", "min": 1, "max": 200000}}      (min/max may be an earlier field name, e.g. "max": "n")
      | {{"type": "str", "min_len": 1, "max_len": "n", "alphabet": "a-z"}}
Rules: fields of a block are read in order, then its nested blocks, and the whole block is repeated "repeat" times.
Use EXACT bounds from the statement (10^5 -> 100000). "sums" = constraints like "the sum of n over all test cases
does not exceed 2*10^5". Only include what the statement states explicitly.
Example (t test cases, each: n, then n integers 1..10^9):
{{"blocks": [{{"fields": [{{"name": "t", "type": "int", "min": 1, "max": 10000}}]}},
             {{"repeat": "t", "fields": [{{"name": "n", "type": "int", "min": 1, "max": 200000}}],
              "blocks": [{{"repeat": "n", "fields": [{{"type": "int", "min": 1, "max": 1000000000}}]}}]}}],
 "sums": [{{"field": "n", "max": 200000}}]}}
{feedback}Answer with the JSON only, in one ```json block."""
