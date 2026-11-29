"""Declarative input schema: the model EXTRACTS it from the statement (JSON), deterministic code CHECKS inputs.

A second, independent validity layer on top of the model-written validator (idea from the master branch's integer
layouts, extended: nested repeated blocks for multi-test inputs, bounds that refer to earlier fields, strings,
sum constraints). Tokens are whitespace separated; line structure is not checked.

Schema JSON:
{"blocks": [BLOCK, ...], "sums": [{"field": "n", "max": 200000}]}
BLOCK = {"repeat": 1 | "t" (name of an earlier field) | "n-1" (name +- int),
         "fields": [FIELD, ...]   and/or   "blocks": [BLOCK, ...]}
FIELD = {"name": "n" (optional), "type": "int", "min": int | "name", "max": int | "name"}
      | {"type": "str", "min_len": int | "name", "max_len": int | "name", "alphabet": "a-z" | "01" | "a-zA-Z0-9" | ...}
"""
import re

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


def check(schema, text):
    """None if `text` matches the schema, else the reason."""
    words = text.split()
    pos = [0]
    sums = {}

    def block(b, scope):
        """Reads one block; names read in a NON-repeated block stay visible to the following blocks (scope is
        updated in place), names inside repeated blocks are local to each repetition."""
        rep = _resolve(b.get("repeat", 1), scope)
        if not 0 <= rep <= MAX_REPEAT:
            return f"repeat count {rep} out of range"
        for _ in range(rep):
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
    except SchemaError as e:
        return f"schema error: {e}"
    return None


def well_formed(schema):
    """Light structural check of the JSON the model produced."""
    if not isinstance(schema, dict) or not isinstance(schema.get("blocks"), list) or not schema["blocks"]:
        return False

    def ok(b, depth):
        if not isinstance(b, dict) or depth > 6:
            return False
        if not isinstance(b.get("fields", []), list) or not isinstance(b.get("blocks", []), list):
            return False
        if not b.get("fields") and not b.get("blocks"):
            return False
        return all(isinstance(f, dict) for f in b.get("fields", [])) and all(ok(s, depth + 1) for s in b.get("blocks", []))
    return all(ok(b, 0) for b in schema["blocks"]) and isinstance(schema.get("sums", []), list)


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
