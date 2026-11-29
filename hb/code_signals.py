"""Static signals in a wrong solution that point to a specific attack (no model, no execution).

randomness(): the solution draws random numbers. A randomized solution is attacked with inputs on which it fails
              in EVERY run (the judge runs it once; a hack that fails only sometimes is not reliable).
recursion():  the solution has recursive functions. Without memoization and with several self-calls the number of
              calls can explode (TLE); a deep chain can overflow the stack or Python's recursion limit (RE).
"""
import ast
import re
from dataclasses import dataclass, field

_PY_RANDOM = re.compile(r"\b(random\.\w+\s*\(|np\.random\.\w+|numpy\.random\.\w+|secrets\.\w+\s*\()")
_PY_FROM = re.compile(r"^\s*from\s+random\s+import\s+(.+)$", re.M)
_CPP_RANDOM = re.compile(r"\b(rand\s*\(|srand\s*\(|mt19937(_64)?|random_device|minstd_rand|default_random_engine|"
                         r"random_shuffle|shuffle\s*\(|uniform_(int|real)_distribution)")
_TIME_SEED = re.compile(r"time\s*\(|chrono|random_device|clock\s*\(|getpid|urandom|seed\s*\(\s*\)")
_FIXED_SEED = re.compile(r"(?:\bseed|srand|mt19937(?:_64)?\s+\w+|mt19937(?:_64)?)\s*[({]\s*(\d+)\s*[)}]")
_MEMO = re.compile(r"lru_cache|@cache\b|functools\.cache|\bmemo\w*\b|\bcache\w*\b|\bdp\w*\b")
_CPP_FUNC = re.compile(r"^[ \t]*(?:static\s+|inline\s+)*[\w:<>,\s\*&]+?\b(\w+)\s*\(([^;{}()]*)\)\s*(?:const\s*)?\{",
                       re.M)
_CPP_NOT_FUNC = {"if", "for", "while", "switch", "return", "main", "catch"}


@dataclass
class RandomSignal:
    lines: list = field(default_factory=list)   # [(line number, text)]
    seeding: str = "none"                       # fixed | time | default | none

    @property
    def found(self):
        return bool(self.lines)

    def describe(self):
        how = {"fixed": "a FIXED seed (the run is deterministic)", "time": "a time / hardware seed (every run differs)",
               "default": "the library's default seed (deterministic)", "none": "no explicit seeding"}[self.seeding]
        return f"randomness with {how} at lines " + ", ".join(str(n) for n, _ in self.lines[:8])


@dataclass
class RecursiveFunction:
    name: str
    line: int
    self_calls: int        # recursive call sites in the body
    memoized: bool

    @property
    def kind(self):
        """'branching': several self-calls and no memo -> exponential IF the subproblems overlap (divide and conquer
        on disjoint halves is not). 'deep': one self-call, the depth follows the input (long chains) -> stack
        overflow / RecursionError (RE) or a slow chain."""
        return "branching" if self.self_calls >= 2 and not self.memoized else "deep"


@dataclass
class RecursionSignal:
    functions: list = field(default_factory=list)
    recursion_limit: int | None = None          # Python sys.setrecursionlimit value, if raised

    @property
    def found(self):
        return bool(self.functions)

    def describe(self):
        parts = [f"{f.name}() at line {f.line}: {f.self_calls} recursive call site(s), "
                 f"{'memoized' if f.memoized else 'NOT memoized'} -> {f.kind}" for f in self.functions[:5]]
        if any(f.kind == "branching" for f in self.functions):
            parts.append("branching = exponential only if the recursive calls overlap (not for disjoint halves)")
        if self.recursion_limit:
            parts.append(f"sys.setrecursionlimit({self.recursion_limit})")
        return "; ".join(parts)


def randomness(src: str, lang: str) -> RandomSignal:
    """Lines that really DRAW random numbers (an unused `import random` is not a signal)."""
    pattern = _PY_RANDOM if lang == "py" else _CPP_RANDOM
    if lang == "py":   # names imported with `from random import ...` count only where they are called
        names = {n.strip().split(" as ")[-1].strip() for m in _PY_FROM.finditer(src) for n in m.group(1).split(",")}
        names = sorted(n for n in names if n.isidentifier())
        if names:
            calls = "|".join(map(re.escape, names))
            pattern = re.compile(pattern.pattern + rf"|(?<![\w.])({calls})\s*\(")
    lines = [(i, ln.strip()) for i, ln in enumerate(src.splitlines(), 1)
             if pattern.search(ln) and not ln.lstrip().startswith(("#", "//", "import ", "from "))]
    sig = RandomSignal(lines=lines)
    if not lines:
        return sig
    text = "\n".join(ln for _, ln in lines)
    if _TIME_SEED.search(text):
        sig.seeding = "time"
    elif _FIXED_SEED.search(text):
        sig.seeding = "fixed"
    elif lang != "py" and re.search(r"\brand\s*\(", text) and not re.search(r"\bsrand\b", text):
        sig.seeding = "default"     # rand() without srand(): seed 1
    elif lang != "py" and re.search(r"mt19937(_64)?\s+\w+\s*;", src):
        sig.seeding = "default"     # default-constructed engine
    elif lang == "py":
        sig.seeding = "time"        # Python seeds from os.urandom when seed() is never called
    return sig


def recursion(src: str, lang: str) -> RecursionSignal:
    return _py_recursion(src) if lang == "py" else _cpp_recursion(src)


def _py_recursion(src):
    sig = RecursionSignal()
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return sig
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "attr", None) == "setrecursionlimit" and node.args:
            sig.recursion_limit = _int_value(node.args[0])
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            calls = sum(1 for c in ast.walk(node) if isinstance(c, ast.Call)
                        and (getattr(c.func, "id", None) == node.name or getattr(c.func, "attr", None) == node.name))
            if calls:
                decorated = any("cache" in ast.unparse(d) for d in node.decorator_list)
                body = ast.unparse(node)
                sig.functions.append(RecursiveFunction(node.name, node.lineno, calls,
                                                       decorated or bool(_MEMO.search(body))))
    return sig


def _int_value(node):
    """Value of a constant integer expression such as 10**6 or 2 * 10 ** 5 + 7 (None for anything else)."""
    ops = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b, ast.Mult: lambda a, b: a * b,
           ast.FloorDiv: lambda a, b: a // b if b else None, ast.Pow: lambda a, b: a ** b if 0 <= b <= 64 else None,
           ast.LShift: lambda a, b: a << b if 0 <= b <= 64 else None}
    if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        v = _int_value(node.operand)
        return None if v is None else -v
    if isinstance(node, ast.BinOp) and type(node.op) in ops:
        a, b = _int_value(node.left), _int_value(node.right)
        return None if a is None or b is None else ops[type(node.op)](a, b)
    return None


def _cpp_recursion(src):
    sig = RecursionSignal()
    clean = re.sub(r"//[^\n]*|/\*.*?\*/", "", src, flags=re.S)
    for m in _CPP_FUNC.finditer(clean):
        name = m.group(1)
        if name in _CPP_NOT_FUNC:
            continue
        start = m.end() - 1   # the opening brace
        depth, i = 0, start
        while i < len(clean):
            depth += {"{": 1, "}": -1}.get(clean[i], 0)
            if depth == 0:
                break
            i += 1
        body = clean[start:i + 1]
        calls = len(re.findall(rf"(?<![\w.]){re.escape(name)}\s*\(", body))
        if calls:
            line = clean.count("\n", 0, m.start(1)) + 1
            sig.functions.append(RecursiveFunction(name, line, calls, bool(_MEMO.search(body))))
    return sig
