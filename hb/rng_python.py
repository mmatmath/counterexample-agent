"""Recognise calls to the standard Python random module without executing source code."""
import ast


_DRAWS = frozenset("""
    random getrandbits randbytes randrange randint choice choices shuffle sample uniform triangular
    betavariate binomialvariate expovariate gammavariate gauss lognormvariate normalvariate
    vonmisesvariate paretovariate weibullvariate
""".split())
_ENTROPY = {
    "time": {"time", "time_ns", "monotonic", "monotonic_ns", "perf_counter", "perf_counter_ns"},
    "os": {"urandom", "getrandom"},
    "secrets": {"randbits", "randbelow", "choice", "token_bytes", "token_hex", "token_urlsafe"},
}
_METHODS = _DRAWS | {"seed", "setstate"}
_DEFAULT = ("rng", "default")
_UNKNOWN = ("unknown",)


def _member(base, name):
    if base == ("module", "random"):
        if name in ("Random", "SystemRandom"):
            return ("constructor", name)
        base = _DEFAULT
    if base[0] == "rng" and name in _METHODS:
        return ("method", base, name)
    if base[0] == "module" and name in _ENTROPY.get(base[1], ()):
        return ("entropy",)
    return _UNKNOWN


def _seed(value):
    if value[0] == "none":
        return "environment"
    return value[1] if value[0] == "value" else "unknown"


def _combined(values):
    if "unknown" in values:
        return "unknown"
    return "environment" if "environment" in values else "fixed"


def _bound_names(node):
    """Local Python bindings shadow outer names even before their first assignment."""
    names, external = set(), set()
    stack = list(node.body)
    while stack:
        item = stack.pop()
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(item.name)
            continue
        if isinstance(item, (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            continue
        if isinstance(item, ast.Name) and isinstance(item.ctx, (ast.Store, ast.Del)):
            names.add(item.id)
        elif isinstance(item, ast.alias):
            names.add(item.asname or item.name.split(".")[0])
        elif isinstance(item, ast.ExceptHandler) and item.name:
            names.add(item.name)
        elif isinstance(item, (ast.Global, ast.Nonlocal)):
            external.update(item.names)
        stack.extend(ast.iter_child_nodes(item))
    return names - external


def _wrapper_call(node):
    """Only a direct return or a single expression forwards an established RNG operation."""
    body = node.body
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        body = body[1:]
    if len(body) == 1 and isinstance(body[0], (ast.Return, ast.Expr)) and isinstance(body[0].value, ast.Call):
        return body[0].value
    return None


class _WorkLimit(Exception):
    pass


class _Scanner(ast.NodeVisitor):
    def __init__(self, source):
        self.lines = source.encode("utf-8").splitlines(keepends=True)
        self.names = {}
        self.seeds = {_DEFAULT: "environment"}
        self.hits = {}
        self.current = {}
        self.functions = {}
        self.pending = []
        self.called = set()
        self.active = set()
        self.remaining = 200_000

    def visit(self, node):
        self.remaining -= 1
        if self.remaining <= 0:
            raise _WorkLimit
        return super().visit(node)

    def mark(self, node, kind, seed):
        self.current[node] = seed
        prior = self.hits.get(node)
        if prior and prior[1] != seed:
            seed = "unknown"
        self.hits[node] = (kind, seed)

    def snippet(self, node):
        first = self.lines[node.lineno - 1][node.col_offset:]
        if node.lineno == node.end_lineno:
            text = first[:node.end_col_offset - node.col_offset]
        else:
            pieces = [first, *self.lines[node.lineno:node.end_lineno - 1], self.lines[node.end_lineno - 1][:node.end_col_offset]]
            text = b"".join(pieces)
        return text.decode("utf-8", errors="replace").strip()

    def value(self, node):
        return self.visit(node) or _UNKNOWN

    def visit_Name(self, node):
        if isinstance(node.ctx, ast.Del):
            self.names[node.id] = _UNKNOWN
        if node.id in self.names:
            return self.names[node.id]
        return ("conversion",) if node.id in ("int", "float", "str", "bytes", "round") else _UNKNOWN

    def visit_Constant(self, node):
        if node.value is None:
            return ("none",)
        return ("value", "fixed") if isinstance(node.value, (str, bytes, int, float)) else _UNKNOWN

    def visit_UnaryOp(self, node):
        return ("value", _seed(self.value(node.operand)))

    def visit_BinOp(self, node):
        return ("value", _combined([_seed(self.value(node.left)), _seed(self.value(node.right))]))

    def visit_Attribute(self, node):
        return _member(self.value(node.value), node.attr)

    def visit_Import(self, node):
        for item in node.names:
            self.names[item.asname or item.name.split(".")[0]] = ("module", item.name)

    def visit_ImportFrom(self, node):
        module = ("module", node.module) if not node.level else _UNKNOWN
        for item in node.names:
            self.names[item.asname or item.name] = _member(module, item.name)

    def bind(self, target, value):
        if isinstance(target, ast.Name):
            self.names[target.id] = value
        elif isinstance(target, (ast.List, ast.Tuple)):
            for element in target.elts:
                self.bind(element, _UNKNOWN)
        else:
            self.visit(target)

    def visit_Assign(self, node):
        value = self.value(node.value)
        for target in node.targets:
            self.bind(target, value)

    def visit_AnnAssign(self, node):
        if node.value is not None:
            self.bind(node.target, self.value(node.value))

    def visit_NamedExpr(self, node):
        value = self.value(node.value)
        self.bind(node.target, value)
        return value

    def visit_AugAssign(self, node):
        self.visit(node.value)
        self.bind(node.target, _UNKNOWN)

    def visit_Call(self, node):
        self.current.pop(node, None)
        target = self.value(node.func)
        args = [self.value(arg) for arg in node.args]
        kwargs = {kw.arg: self.value(kw.value) for kw in node.keywords}
        if target[0] in ("constructor", "method"):
            return self.rng_call(node, target, args, kwargs)
        if target[0] == "entropy":
            return ("value", "environment")
        if target[0] == "conversion" and args:
            return ("value", _combined([_seed(arg) for arg in args]))
        if target[0] == "function":
            func = target[1]
            forwarded = _wrapper_call(func)
            if func not in self.active and len(self.active) < 8:
                self.called.add(func)
                result = self.function_body(func, args, kwargs, forwarded)
                if forwarded in self.current:
                    self.mark(node, "wrapper", self.current[forwarded])
                return result or _UNKNOWN
        return _UNKNOWN

    def rng_call(self, node, target, args, kwargs):
        if target[0] == "constructor":
            owner = ("rng", target[1], object())
            seed = "environment" if target[1] == "SystemRandom" else _seed(args[0] if args else kwargs.get("x", _UNKNOWN if None in kwargs else ("none",)))
            self.seeds[owner] = seed
            self.mark(node, "constructor", seed)
            return owner
        _, owner, name = target
        if name in ("seed", "setstate"):
            value = args[0] if args else kwargs.get("a", _UNKNOWN if None in kwargs else ("none",))
            seed = "unknown" if name == "setstate" else _seed(value)
            if len(owner) > 2 and owner[1] == "SystemRandom":
                seed = "environment"
            self.seeds[owner] = seed
            self.mark(node, "seed", seed)
            return ("none",)
        seed = self.seeds.get(owner, "unknown")
        self.mark(node, "draw", seed)
        return ("value", seed)

    def visit_FunctionDef(self, node):
        # Defaults and decorators are evaluated in the defining scope.
        defaults = [self.value(v) for v in node.args.defaults]
        kw_defaults = [self.value(v) if v is not None else _UNKNOWN for v in node.args.kw_defaults]
        for dec in node.decorator_list:
            self.visit(dec)
        self.functions[node] = (self.names, defaults, kw_defaults)
        self.names[node.name] = _UNKNOWN if node.decorator_list else ("function", node)
        if node not in self.pending:
            self.pending.append(node)

    visit_AsyncFunctionDef = visit_FunctionDef

    def function_body(self, node, values, keywords, forwarded=None):
        outer, defaults, kw_defaults = self.functions[node]
        parent = self.names
        self.names = dict(outer)
        self.names.update(dict.fromkeys(_bound_names(node), _UNKNOWN))
        args = node.args
        params = args.posonlyargs + args.args
        fallback = [_UNKNOWN] * (len(params) - len(defaults)) + defaults
        for i, (arg, default) in enumerate(zip(params, fallback)):
            self.names[arg.arg] = values[i] if i < len(values) else keywords.get(arg.arg, default)
        for arg, default in zip(args.kwonlyargs, kw_defaults):
            self.names[arg.arg] = keywords.get(arg.arg, default)
        for arg in (args.vararg, args.kwarg):
            if arg:
                self.names[arg.arg] = _UNKNOWN
        self.active.add(node)
        try:
            if forwarded is not None:
                return self.value(forwarded)
            for stmt in node.body:
                self.visit(stmt)
        finally:
            self.active.remove(node)
            self.names = parent

    def visit_withitem(self, node):
        self.visit(node.context_expr)
        if node.optional_vars:
            self.bind(node.optional_vars, _UNKNOWN)

    def visit_ExceptHandler(self, node):
        if node.type is not None:
            self.visit(node.type)
        if node.name:
            self.names[node.name] = _UNKNOWN
        for stmt in node.body:
            self.visit(stmt)

    def visit_ClassDef(self, node):
        parent = self.names
        self.names = dict(parent)
        for stmt in node.body:
            self.visit(stmt)
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                _, defaults, kw_defaults = self.functions[stmt]
                self.functions[stmt] = (parent, defaults, kw_defaults)
        self.names = parent
        self.names[node.name] = _UNKNOWN

    def visit_Lambda(self, node):
        parent = self.names
        self.names = dict(parent)
        for arg in ast.walk(node.args):
            if isinstance(arg, ast.arg):
                self.names[arg.arg] = _UNKNOWN
        self.visit(node.body)
        self.names = parent

    def comprehension(self, node):
        parent = self.names
        self.names = dict(parent)
        for gen in node.generators:
            self.visit(gen.iter)
            self.bind(gen.target, _UNKNOWN)
            for cond in gen.ifs:
                self.visit(cond)
        for expr in (node.key, node.value) if isinstance(node, ast.DictComp) else (node.elt,):
            self.visit(expr)
        self.names = parent

    visit_ListComp = visit_SetComp = visit_GeneratorExp = visit_DictComp = comprehension

    def branch(self, first, second, loop_target=None):
        parent = self.names
        seeds = self.seeds.copy()
        self.names = dict(parent)
        if loop_target is not None:
            self.bind(loop_target, _UNKNOWN)
        for stmt in first:
            self.visit(stmt)
        left, left_seeds = self.names, self.seeds
        self.names, self.seeds = dict(parent), dict(seeds)
        for stmt in second:
            self.visit(stmt)
        right = self.names
        parent.update({k: left.get(k) if left.get(k) == right.get(k) else _UNKNOWN for k in left.keys() | right.keys()})
        self.names = parent
        self.seeds = {k: left_seeds[k] if k in left_seeds and left_seeds[k] == self.seeds.get(k) else "unknown"
                      for k in left_seeds.keys() | self.seeds.keys()}

    def visit_If(self, node):
        self.visit(node.test)
        if isinstance(node.test, ast.Constant):
            for stmt in node.body if node.test.value else node.orelse:
                self.visit(stmt)
        else:
            self.branch(node.body, node.orelse)

    def visit_While(self, node):
        self.visit(node.test)
        self.branch(node.body, node.orelse)

    def visit_For(self, node):
        self.visit(node.iter)
        self.branch(node.body, [], node.target)
        for stmt in node.orelse:
            self.visit(stmt)


def scan_python(source: str) -> list[dict]:
    """Return one row per statically recognised call, sorted by source location."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return []
    scanner = _Scanner(source)
    try:
        scanner.visit(tree)
        for func in scanner.pending:
            if func not in scanner.called:
                seeds = scanner.seeds.copy()
                scanner.function_body(func, [], {})
                scanner.seeds = seeds
    except (_WorkLimit, RecursionError):
        # Incomplete control flow cannot establish the provenance of a stream.
        scanner.hits = {node: (kind, "unknown") for node, (kind, _) in scanner.hits.items()}
    return [{"line": call.lineno, "snippet": scanner.snippet(call), "kind": scanner.hits[call][0],
             "seed": scanner.hits[call][1]}
            for call in sorted(scanner.hits, key=lambda call: (call.lineno, call.col_offset, call.end_col_offset))]
