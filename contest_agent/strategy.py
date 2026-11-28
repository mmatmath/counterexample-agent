from __future__ import annotations

import hashlib
import json
import math
import random
import re
from dataclasses import dataclass


FAMILIES = ("small", "boundary", "stress", "mutation", "metamorphic", "code", "worst", "native", "properties")
MODES = {"tokens", "unordered_lines", "float", "score_matrix", "custom"}


class PlanError(ValueError):
    pass


INTEGER = re.compile(r"[+-]?[0-9]+")


def fits_layout(words: list[str], layout: list) -> bool:
    values = {}
    next_word = 0
    for block in layout:
        repeat = block.get("repeat", 1)
        if isinstance(repeat, str):
            repeat = values.get(repeat, -1)
        fields = block["fields"]
        if repeat < 0 or next_word + repeat * len(fields) > len(words):
            return False
        for _ in range(repeat):
            for field in fields:
                word = words[next_word]
                next_word += 1
                if len(word) > 24 or not INTEGER.fullmatch(word):
                    return False
                value = int(word)
                if not field["min"] <= value <= field["max"]:
                    return False
                if field.get("name"):
                    values[field["name"]] = value
    return next_word == len(words)


def read_layout(value: object) -> list:
    if not isinstance(value, list) or len(value) > 24:
        raise PlanError("invalid integer layout")
    names = set()
    for block in value:
        if not isinstance(block, dict):
            raise PlanError("invalid layout block")
        repeat, fields = block.get("repeat", 1), block.get("fields")
        if not (type(repeat) is int and 0 <= repeat <= 10**7 or isinstance(repeat, str) and repeat in names):
            raise PlanError("layout repeat must be a count or an earlier name")
        if not isinstance(fields, list) or not 1 <= len(fields) <= 16:
            raise PlanError("invalid layout fields")
        for field in fields:
            if (not isinstance(field, dict) or type(field.get("min")) is not int
                    or type(field.get("max")) is not int or field["min"] > field["max"]):
                raise PlanError("invalid layout bounds")
            name = field.get("name")
            if name is not None:
                if not isinstance(name, str) or not name or name in names or repeat != 1:
                    raise PlanError("invalid layout field name")
                names.add(name)
    return value


def score_input(words: list[str]) -> list[int] | None:
    if not words or len(words[0]) > 8 or not all(len(word) <= 12 and INTEGER.fullmatch(word) for word in words):
        return None
    n, *scores = map(int, words)
    if n < 1 or len(scores) != n or scores != sorted(scores, reverse=True):
        return None
    cumulative = 0
    for count, score in enumerate(reversed(scores), 1):
        cumulative += score
        if score > 2 * (n - 1) or cumulative < count * (count - 1):
            return None
    return scores if cumulative == n * (n - 1) else None


HELPERS = r"""
function rng(seed) {
  let state = seed >>> 0;
  return (lo, hi) => {
    state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
    return lo + Math.floor(state / 4294967296 * (hi - lo + 1));
  };
}
function shuffle(values, pick) {
  const a = values.slice();
  for (let i = a.length - 1; i > 0; --i) {
    const j = pick(0, i);
    [a[i], a[j]] = [a[j], a[i]];
  }
  return a;
}
function connectedEdges(n, m, pick) {
  const edges = [];
  if (n < 2 || m < n - 1) return edges;
  for (let i = 2; i <= n; ++i) edges.push([i, pick(1, i - 1)]);
  while (edges.length < m) {
    const a = pick(1, n);
    let b = pick(1, n - 1);
    if (b >= a) ++b;
    edges.push([a, b]);
  }
  return edges;
}
function integerWords(input) {
  const words = input.trim().split(/\s+/);
  return words.every(w => /^[+-]?[0-9]+$/.test(w)) ? words : null;
}
"""


def js_call(source: str, function: str, *args):
    try:
        import quickjs
    except ImportError as error:
        raise PlanError("QuickJS is unavailable; install requirements.txt") from error
    try:
        ctx = quickjs.Context()
        ctx.set_memory_limit(96 * 1024 * 1024)
        ctx.set_max_stack_size(512 * 1024)
        text_size = sum(len(arg) for arg in args if isinstance(arg, str))
        ctx.set_time_limit(0.45 + min(1.55, text_size / 750_000) if function in {"valid", "check"} else 0.45)
        seed = args[0] if function == "generate" else args[1] if function == "mutate" else 0
        random_source = f"Math.random = (() => {{ const pick = rng({seed & 0xffffffff});"
        random_source += " return () => pick(0, 4294967295) / 4294967296; })();"
        ctx.eval("'use strict';\n" + HELPERS + "\n" + random_source + "\n" + source)
        arguments = []
        for index, arg in enumerate(args):
            if isinstance(arg, str) and "\0" not in arg:
                name = f"__contest_arg_{index}"
                ctx.set(name, arg)
                arguments.append(name)
            else:
                arguments.append(json.dumps(arg, ensure_ascii=True))
        result = ctx.eval(f"JSON.stringify({function}({','.join(arguments)}))")
        return json.loads(result) if result is not None else None
    except (quickjs.JSException, TypeError, ValueError) as error:
        detail = str(error).split("\n", 1)[0][:180]
        raise PlanError(f"generated {function} failed: {detail}") from error


@dataclass(frozen=True)
class Plan:
    mode: str
    validator: str
    generator: str
    checker: str
    mutation: str
    max_bytes: int
    epsilon: float
    probes: list
    input_tokens: str = "mixed"
    allow_eof_input: bool = False
    layout: list | None = None

    @classmethod
    def from_json(cls, data: dict) -> Plan:
        if not isinstance(data, dict) or not isinstance(data.get("mode"), str) or data["mode"] not in MODES:
            raise PlanError("invalid checker mode")
        fields = {name: data.get(name, "") for name in ("validator", "generator", "checker", "mutation")}
        if any(not isinstance(value, str) or len(value) > 24000 for value in fields.values()):
            raise PlanError("invalid JavaScript hook")
        layout = read_layout(data.get("layout") or [])
        if ((not fields["validator"] and not layout and data["mode"] != "score_matrix")
                or (data["mode"] == "custom" and not fields["checker"])):
            raise PlanError("missing validator, complete layout, or custom checker")
        maximum = data.get("max_bytes", 15 * 1024 * 1024)
        if type(maximum) is not int or not 1 <= maximum <= 15 * 1024 * 1024:
            raise PlanError("invalid input byte limit")
        epsilon = data.get("epsilon", 1e-9)
        if type(epsilon) not in (int, float) or not 0 < epsilon <= 0.01:
            raise PlanError("invalid epsilon")
        probes = data.get("probes", [])
        if not isinstance(probes, list) or len(probes) > 8:
            raise PlanError("invalid calibration probes")
        input_tokens = data.get("input_tokens", "mixed")
        eof_input = data.get("allow_eof_input", False)
        if input_tokens not in ("mixed", "integers") or type(eof_input) is not bool:
            raise PlanError("invalid input grammar")
        return cls(data["mode"], **fields, max_bytes=maximum, epsilon=epsilon, probes=probes,
                   input_tokens=input_tokens, allow_eof_input=eof_input, layout=layout)

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(json.dumps(vars(self), sort_keys=True).encode()).hexdigest()

    def valid(self, raw: str, cap: int) -> bool:
        return self.rejection(raw, cap) is None

    def rejection(self, raw: str, cap: int) -> str | None:
        if not raw.strip():
            return "empty input"
        if len(raw.encode()) > min(cap, self.max_bytes):
            return "input byte limit exceeded"
        words = raw.split()
        if self.input_tokens == "integers" and not all(INTEGER.fullmatch(word) for word in words):
            return "expected integer tokens"
        if self.layout and not fits_layout(words, self.layout):
            return "token count or field bounds violate the layout"
        if self.mode == "score_matrix" and score_input(words) is None:
            return "score matrix input is infeasible or malformed"
        if self.validator and js_call(self.validator, "valid", raw) is not True:
            return "plan validator did not accept the input"
        return None

    def check(self, raw: str, actual: str, expected: str) -> bool:
        if self.mode == "custom":
            answer = js_call(self.checker, "check", raw, actual, expected)
            if type(answer) is not bool:
                raise PlanError("checker must return a boolean")
            return answer
        if self.mode == "score_matrix":
            try:
                n, *scores = map(int, raw.split())
                values = [int(word) for word in actual.split()]
            except ValueError:
                return False
            if n < 1 or len(scores) != n or len(values) != n * n or not set(values) <= {0, 1, 2}:
                return False
            return all(values[i * n + i] == 0 and sum(values[i * n:(i + 1) * n]) == scores[i]
                       for i in range(n)) and all(values[i * n + j] + values[j * n + i] == 2
                                                   for i in range(n) for j in range(i))
        if self.mode == "unordered_lines":
            return sorted(tuple(line.split()) for line in actual.splitlines() if line.strip()) == sorted(
                tuple(line.split()) for line in expected.splitlines() if line.strip())
        if self.mode == "float":
            left, right = actual.split(), expected.split()
            if len(left) != len(right):
                return False
            for a, b in zip(left, right):
                try:
                    x, y = float(a), float(b)
                except ValueError:
                    if a != b:
                        return False
                    continue
                if not (math.isfinite(x) and math.isfinite(y) and math.isclose(
                        x, y, rel_tol=self.epsilon, abs_tol=self.epsilon)):
                    return False
            return True
        return actual.split() == expected.split()

    def calibrate(self, samples: tuple[tuple[str, str], ...], cap: int) -> None:
        if not samples:
            raise PlanError("missing published samples for calibration")
        self.calibrate_input(samples, cap)
        self.calibrate_output(samples)

    def calibrate_input(self, samples: tuple[tuple[str, str], ...], cap: int) -> None:
        for index, (raw, _) in enumerate(samples):
            if not self.valid(raw, cap):
                raise PlanError(f"validator rejected published sample {index}")
            if self.valid(raw + "\n__INVALID_INPUT__\n", cap):
                raise PlanError(f"validator accepted invalid trailing text on sample {index}")
            if not self.allow_eof_input and self.valid(raw + "\n0\n", cap):
                raise PlanError(f"validator accepted an extra numeric token on sample {index}")

    def calibrate_output(self, samples: tuple[tuple[str, str], ...]) -> None:
        for index, (raw, answer) in enumerate(samples):
            if not self.check(raw, answer, answer):
                raise PlanError(f"checker rejected published sample {index}")
            if self.check(raw, answer + "\n__INVALID_OUTPUT__", answer):
                raise PlanError("checker accepted additional invalid output")
            if self.mode == "custom" and self.check(raw, "__INVALID_OUTPUT__", answer):
                raise PlanError(f"checker accepted entirely malformed output on sample {index}")
        for probe in self.probes:
            if (not isinstance(probe, dict) or type(probe.get("sample")) is not int
                    or not 0 <= probe["sample"] < len(samples)
                    or type(probe.get("accept")) is not bool
                    or not isinstance(probe.get("output"), str)):
                raise PlanError("invalid output calibration probe")
            raw, answer = samples[probe["sample"]]
            if self.check(raw, probe["output"], answer) != probe["accept"]:
                detail = f"checker disagreed with its own probe for sample {probe['sample']}, expected {probe['accept']}"
                if self.mode == "tokens" and self.checker:
                    detail += ". Tokens mode ignores the custom checker hook."
                if "\\n" in probe["output"] and "\n" not in probe["output"]:
                    detail += " The probe contains literal backslash-n sequences."
                raise PlanError(detail)


def generic_mutation(raw: str, rng: random.Random, hints: list[int]) -> str:
    numbers = list(re.finditer(r"(?<!\S)[-+]?\d{1,15}(?=\s|$)", raw))
    if not numbers:
        return raw
    token = rng.choice(numbers)
    n = int(token[0])
    value = rng.choice([n - 1, n + 1, n * 2, 0, 1, *hints])
    return raw[:token.start()] + str(value) + raw[token.end():]


def candidate(plan: Plan, family: str, seed: int, size: int, pool: list[str], hints: list[int]) -> str | None:
    rng = random.Random(seed)
    if family in {"mutation", "metamorphic"} and pool:
        if plan.mutation:
            value = js_call(plan.mutation, "mutate", rng.choice(pool), seed, family)
        elif family == "mutation":
            value = generic_mutation(rng.choice(pool), rng, hints)
        else:
            return None
    elif plan.generator and family not in {"mutation", "metamorphic"}:
        value = js_call(plan.generator, "generate", seed, family, size, hints)
    else:
        return None
    if value is not None and not isinstance(value, str):
        raise PlanError("generator must return text or null")
    return value
