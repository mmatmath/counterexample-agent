"""Lexical RNG inspection for C and C++. Input is never compiled or executed."""
import bisect
import re


_TOKEN = re.compile(
    r'(?P<directive>^[ \t]*\#(?:\\\r?\n|[^\n])*)'
    r'|(?P<comment>//(?:\\\r?\n|[^\n])*|/\*[\s\S]*?(?:\*/|\Z))'
    r'|(?P<raw>(?:u8|[uUL])?R"(?P<delimiter>[^\s()\\]{0,16})\([\s\S]*?(?:\)(?P=delimiter)"|\Z))'
    r'''|(?P<literal>(?:u8|[uUL])?(?:"(?:\\[\s\S]|[^"\\])*"|'(?:\\[\s\S]|[^'\\])*'))'''
    r"|(?P<number>\d[\w']*)|(?P<word>[A-Za-z_]\w*)|(?P<symbol>::|->|==|[^\s])",
    re.MULTILINE,
)
_IDENT = re.compile(r"[A-Za-z_]\w*\Z")
_ENGINES = {"mt19937", "mt19937_64", "random_device"}
_TYPES = _ENGINES | {"void", "int", "long", "short", "unsigned", "signed", "double", "float",
                     "char", "bool", "size_t", "const", "struct", "class", "auto"}
_CONTROLS = {"if", "for", "while", "switch", "catch", "sizeof", "alignof", "decltype",
             "noexcept", "return", "co_return", "throw", "else", "do", "static_cast", "static_assert"}
_CASTS = {"static_cast", "unsigned", "signed", "int", "long", "size_t", "uint32_t",
          "uint64_t", "int32_t", "int64_t", "result_type"}
_TIME = {"time", "clock", "clock_gettime", "timespec_get", "gettimeofday", "getpid", "getrandom",
         "getentropy", "getenv", "arc4random", "now"}
_OPEN = {"(": ")", "[": "]", "{": "}"}


def _tokens(source):
    words, line_numbers, directives = [], [], []
    starts = [0, *(m.end() for m in re.finditer("\n", source))]
    active, guards = True, []
    for match in _TOKEN.finditer(source):
        kind = match.lastgroup
        if kind == "directive":
            directive = match.group()
            header = re.match(r"\s*#\s*(\w+)(.*)", directive, re.S)
            if not header:
                continue
            name, condition = header.groups()
            condition = condition.strip()
            if name in ("if", "ifdef", "ifndef"):
                known = condition if name == "if" and condition in ("0", "1") else None
                guards.append((active, known))
                active = active and known != "0"
            elif name in ("else", "elif") and guards:
                outer, known = guards[-1]
                active = outer and known != "1" and (name == "else" or condition != "0")
                if name == "elif":
                    guards[-1] = (outer, "1" if known == "1" or condition == "1" else None)
            elif name == "endif" and guards:
                active, _ = guards.pop()
            elif active:
                directives.append(directive)
        elif active and kind != "comment":
            word = "<literal>" if kind in ("raw", "literal") else match.group()
            words.append(word)
            line_numbers.append(bisect.bisect_right(starts, match.start()))
    return words, line_numbers, directives


def _pairs(words):
    pairs, stack = {}, []
    for i, word in enumerate(words):
        if word in _OPEN:
            stack.append(i)
        elif stack and word == _OPEN[words[stack[-1]]]:
            start = stack.pop()
            pairs[start] = i
    return pairs


def _declarations(w, pairs, engine_types):
    """Mark function declarators and locate bodies for direct-call propagation."""
    declared, parameters, bodies = set(), set(), []
    type_names = _TYPES | set(engine_types) | {"seed_seq", "uint32_t", "uint64_t"}
    type_names.update(w[i + 1] for i, name in enumerate(w[:-1]) if name in ("struct", "class", "typename", "using"))
    for op, close in pairs.items():
        if w[op] != "(" or not op:
            continue
        name = w[op - 1]
        if not _IDENT.fullmatch(name) or name in _CONTROLS:
            continue
        pos = op - 2
        while pos >= 1 and w[pos] == "::":
            pos -= 2
        while pos >= 0 and w[pos] in ("*", "&"):
            pos -= 1
        if pos < 0 or not _IDENT.fullmatch(w[pos]) or w[pos] in _CONTROLS:
            continue
        j = close + 1
        while j < len(w) and w[j] in ("const", "noexcept", "override", "final"):
            j += 1
        if j >= len(w) or w[j] not in (";", "{"):
            continue
        # A named engine followed by parentheses may instead initialize a variable.
        args = w[op + 1:close]
        if j < len(w) and w[j] == ";" and args:
            if any(token == "(" and idx and _IDENT.fullmatch(args[idx - 1]) and args[idx - 1] not in type_names
                   for idx, token in enumerate(args)):
                continue
            if w[pos] in engine_types:
                head = args[2:] if args[:2] == ["std", "::"] else args
                if not head or head[0] not in type_names or "(" in args or "{" in args:
                    continue
        declared.add(op - 1)
        parameters.update(range(op + 1, close))
        if w[j] == "{" and j in pairs:
            bodies.append((j, pairs[j], name))
    # A local lambda assigned to a name is also a common one-line forwarding wrapper.
    for capture, close in pairs.items():
        if w[capture] != "[" or capture < 2 or w[capture - 1] != "=":
            continue
        name = w[capture - 2]
        j = close + 1
        if j in pairs and w[j] == "(":
            j = pairs[j] + 1
        if _IDENT.fullmatch(name) and j in pairs and w[j] == "{":
            bodies.append((j, pairs[j], name))
    return declared, parameters, bodies


def _stdlib(w, i):
    return (i == 0 or w[i - 1] not in (".", "->", "::") or
            (w[i - 1] == "::" and (i == 1 or w[i - 2] == "std" or w[i - 2] in _CONTROLS or not _IDENT.fullmatch(w[i - 2]))))


def _until(w, pairs, start, stops):
    i = start
    while i < len(w) and w[i] not in stops:
        i = pairs.get(i, i) + 1
    return i


def _seed(expr, symbols, engines):
    if not expr:
        return "fixed"
    marks = set()
    for i, name in enumerate(expr):
        following = expr[i + 1] if i + 1 < len(expr) else ""
        if name in engines:
            marks.add(engines[name][1])
        elif name == "random_device" or (name in _TIME and following == "("):
            marks.add("environment")
        elif name in symbols:
            marks.add(symbols[name])
        elif (_IDENT.fullmatch(name) and name not in _CASTS | _ENGINES |
              {"std", "chrono", "system_clock", "steady_clock", "high_resolution_clock", "time_since_epoch",
               "count", "nullptr", "NULL", "default_seed", "true", "false"}):
            marks.add("unknown")
        elif name == "<literal>":
            marks.add("unknown")
    if "environment" in marks:
        return "environment"
    return "unknown" if "unknown" in marks else "fixed"


def _combined(marks):
    return next(iter(marks)) if len(marks) == 1 else "unknown"


def scan_cpp(source):
    """Return lexical sites ordered by source position. Seed classifications describe visible provenance."""
    if not re.search(r"\b(?:rand|srand|shuffle|mt19937(?:_64)?|random_device)\b", source):
        return []
    source = source.replace("\r\n", "\n").replace("\r", "\n")
    w, line_numbers, directives = _tokens(source)
    lines = source.split("\n")
    pairs = _pairs(w)
    engine_types = {name: name for name in _ENGINES}
    type_tokens, unevaluated = set(), set()
    for i, token in enumerate(w):
        if token in ("sizeof", "decltype", "noexcept", "alignof") and w[i + 1:i + 2] == ["("] and i + 1 in pairs:
            unevaluated.update(range(i + 2, pairs[i + 1]))
        elif token in ("using", "typedef"):
            end = _until(w, pairs, i + 1, {";"})
            part = [name for name in w[i + 1:end] if name not in ("std", "::")]
            if token == "using" and len(part) == 3 and part[1] == "=" and part[2] in engine_types:
                engine_types[part[0]] = engine_types[part[2]]
                type_tokens.update(range(i, end))
            if token == "typedef" and len(part) == 2 and part[0] in engine_types:
                engine_types[part[1]] = engine_types[part[0]]
                type_tokens.update(range(i, end))
    declared, parameters, bodies = _declarations(w, pairs, engine_types)
    symbols, engines, aliases, events, calls = {}, {}, {}, [], []
    by_start = {begin: (end, owner) for begin, end, owner in bodies}
    scopes, owners, dependencies = [], {}, {}
    pending_parameters = {}
    reseeded = {w[i - 2] for i in range(2, len(w)) if w[i - 1:i + 2] == [".", "seed", "("]}
    explicit_c_seed = any(name == "srand" and w[i + 1:i + 2] == ["("] and i not in declared and i not in unevaluated
                          for i, name in enumerate(w))
    open_for_close = {close: op for op, close in pairs.items()}
    for begin in by_start:
        if begin and w[begin - 1] == ")":
            op = open_for_close.get(begin - 1)
            if op is not None:
                for pos in range(op + 1, begin - 2):
                    if w[pos] in engine_types:
                        j = pos + 1
                        while j < begin and w[j] in ("const", "&", "*"):
                            j += 1
                        if j < begin and _IDENT.fullmatch(w[j]):
                            pending_parameters.setdefault(begin, {})[w[j]] = (engine_types[w[pos]], "unknown")
    rng_versions = {}
    versions = {}
    c_seed = "fixed"  # C specifies behavior as if srand(1) before the first explicit seed.

    def emit(i, kind, function, seed):
        events.append((i, {"line": line_numbers[i], "snippet": lines[line_numbers[i] - 1],
                           "kind": kind, "function": function, "seed": seed}))

    # Only simple expression aliases are recognized. Includes and macro definitions are never call sites.
    for directive in directives:
        m = re.match(r"\s*#\s*define\s+(\w+)(\([^)\n]*\))?[ \t]+(.*)", directive)
        if m:
            name, params, body = m.groups()
            expr, _, _ = _tokens(body)
            if params or (len(expr) == 1 and _IDENT.fullmatch(expr[0])):
                aliases[name] = expr
            else:
                symbols[name] = _seed(expr, symbols, engines)

    for i, name in enumerate(w):
        if i in by_start:
            end, owner = by_start[i]
            scopes.append((end, owner, symbols, engines, versions, c_seed))
            symbols, engines, versions = symbols.copy(), engines.copy(), versions.copy()
            engines.update(pending_parameters.get(i, {}))
        if scopes and i == scopes[-1][0]:
            _, _, symbols, engines, versions, c_seed = scopes.pop()
        if scopes:
            owners[i] = scopes[-1][1]
        after = w[i + 1] if i + 1 < len(w) else ""
        if not _IDENT.fullmatch(name) or i in declared or i in parameters or i in type_tokens or i in unevaluated:
            continue
        # Preserve seed provenance through simple definitions and assignments.
        if after == "=":
            expr = w[i + 2:_until(w, pairs, i + 2, {";", ",", "}"})]
            symbols[name] = _seed(expr, symbols, engines)
            lead = expr[2:] if expr[:2] == ["std", "::"] else expr
            if lead and lead[0] in engine_types and lead[1:2] in (["("], ["{"]):
                engine_type = engine_types[lead[0]]
                origin = "environment" if engine_type == "random_device" else _seed(lead[1:], symbols, engines)
                engines[name] = (engine_type, origin)
            elif len(lead) == 1 and lead[0] in engines:
                engines[name] = engines[lead[0]]
        if name in engine_types and _stdlib(w, i):
            engine_type = engine_types[name]
            prefix = i - 1
            while prefix >= 0 and w[prefix] in ("::", "std", "const", "volatile", "thread_local"):
                prefix -= 1
            if prefix >= 0 and w[prefix] == "extern":
                if _IDENT.fullmatch(after) and i + 1 not in declared:
                    engines[after] = (engine_type, "unknown")
                continue
            if after in ("(", "{") and i + 1 in pairs:
                close = pairs[i + 1]
                seed = "environment" if engine_type == "random_device" else _seed(w[i + 2:close], symbols, engines)
                emit(i, "constructor", engine_type, seed)
                if w[close + 1:close + 3] == ["(", ")"]:
                    emit(close + 1, "draw", name, seed)
            elif _IDENT.fullmatch(after) and i + 1 not in declared and w[i + 2:i + 3] in (
                    [";"], ["("], ["{"], ["="]):
                j = i + 2
                if w[j] in ("(", "{") and j in pairs:
                    expr = w[j + 1:pairs[j]]
                elif w[j] == "=":
                    expr = w[j + 1:_until(w, pairs, j + 1, {";", ","})]
                else:
                    expr = []
                seed = "environment" if engine_type == "random_device" else _seed(expr, symbols, engines)
                engines[after] = (engine_type, seed)
                versions[after] = (owners.get(i), seed)
                emit(i, "constructor", engine_type, seed)
            continue
        if after != "(" or i + 1 not in pairs:
            continue
        close = pairs[i + 1]
        expr = w[i + 2:close]
        if name in ("rand", "srand", "shuffle") and _stdlib(w, i):
            if name == "srand":
                c_seed = _seed(expr, symbols, engines)
                versions["rand"] = (owners.get(i), c_seed)
                emit(i, "seed", name, c_seed)
            elif name == "rand":
                if owners.get(i) and versions.get("rand", (None,))[0] != owners[i]:
                    dependencies[i] = "@rand"
                origin = "unknown" if i in dependencies and owners[i] != "main" and explicit_c_seed else c_seed
                emit(i, "draw", name, origin)
            else:
                start = i + 2
                while (end := _until(w, pairs, start, {",", ")"})) < close:
                    start = end + 1
                emit(i, "draw", name, _seed(w[start:close], symbols, engines) if start < close else "unknown")
        elif name == "seed" and i >= 2 and w[i - 1] == "." and w[i - 2] in engines:
            receiver = w[i - 2]
            seed = _seed(expr, symbols, engines)
            engines[receiver] = (engines[receiver][0], seed)
            versions[receiver] = (owners.get(i), seed)
            emit(i, "seed", receiver + ".seed", seed)
        elif name in engines and _stdlib(w, i):
            # Parenthesized initialization of a named engine is not a draw.
            if i == 0 or w[i - 1] not in engine_types:
                if name in versions and owners.get(i) and versions[name][0] != owners[i]:
                    dependencies[i] = "@" + name
                origin = "unknown" if i in dependencies and owners[i] != "main" and name in reseeded else engines[name][1]
                emit(i, "draw", name, origin)
        elif name not in _CONTROLS and _stdlib(w, i):
            calls.append((i, name, c_seed))
            rng_versions[i] = {key: origin for key, (_, origin) in engines.items()}

    marks = {}
    for macro, expr in aliases.items():
        if "rand" in expr:
            marks[macro] = {"@rand"}
        elif any(name in engines for name in expr):
            marks[macro] = {"@" + name for name in expr if name in engines}

    def resolve(origin, pos, c_origin):
        if origin == "@rand":
            return c_origin
        if origin.startswith("@"):
            return rng_versions[pos].get(origin[1:], "unknown")
        return origin

    for pos, event in events:
        if pos in owners and event["kind"] == "draw":
            marks.setdefault(owners[pos], set()).add(dependencies.get(pos, event["seed"]))
    # Forward one-line wrappers through the call graph, including definitions after their callers.
    for _ in range(len(bodies)):
        changed = False
        for pos, callee, c_origin in calls:
            if pos in owners and callee in marks:
                owner = owners[pos]
                origins = marks.setdefault(owner, set())
                new = marks[callee] - origins
                if new:
                    origins.update(new)
                    changed = True
        if not changed:
            break
    for pos, callee, c_origin in calls:
        if callee in marks:
            emit(pos, "wrapper", callee, _combined({resolve(m, pos, c_origin) for m in marks[callee]}))
    return [event for _, event in sorted(events, key=lambda item: item[0])]
