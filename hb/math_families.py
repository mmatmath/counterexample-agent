"""Generate legal contest input families from mathematical hypotheses and check them against the oracle."""
import ast
import hashlib
import os
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

from .config import setting
from .execute import compile_program, run
from .llm import BudgetExceeded, extract_code

FOCI = (
    "Construct the input backwards from a rare optimal answer. Place one decisive witness among many plausible alternatives.",
    "Determine a property every candidate witness can have and build legal objects on both sides of a mathematical transition. "
    "Choose internal lengths or counts relative to the algorithm's decisions, including distant alternatives.",
    "Compare asymptotic amounts of mathematical work. Construct a scalable valid family that requires many distinct "
    "candidate combinations or comparisons; preserve the answer structure as size grows.",
    "Use an algebraic identity or invariant to build balanced substructures where changing one parameter changes the optimum.",
)
REQUEST = """Design ONE parametric family of valid olympiad inputs to test this mathematical hypothesis:
{focus}
Compare the abstract logic of the candidate algorithm with the reference. Derive a structural construction
which varies the instance's answer or its computational complexity. Use the constraints and the reference
algorithm to choose meaningful separations and sizes. Explain the predicted difference in two sentences.
Return a single Python code block defining generate(seed, scale) -> str. Its return value is one complete input.
scale is 0 for a hand-checkable analogue, 1 near the first structural transition, 2 beyond that transition,
and 3 for a large legal instance. Let seed vary parameters while preserving the construction. Use local
arithmetic and standard mathematical modules only. No I/O or command line code. All four scales must respect
all input guarantees and fit within {limit} bytes. Do not return the expected answer."""

# The model supplies a pure input constructor; this launcher owns all process I/O and the file-size budget.
LAUNCH = """import resource, runpy, sys
limit = int(sys.argv[4])
resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))
generate = runpy.run_path(sys.argv[1])['generate']
value = generate(int(sys.argv[2]), int(sys.argv[3]))
if not isinstance(value, str):
    sys.exit(1)
data = value.encode()
if not data.endswith(b'\\n'):
    data += b'\\n'
if not data.strip() or len(data) > limit:
    sys.exit(1)
sys.stdout.buffer.write(data)
"""
MODULES = {"bisect", "collections", "fractions", "functools", "heapq", "itertools", "math", "random", "statistics", "string"}


def usable_source(code):
    if not code or len(code) > 40000:
        return False
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError):
        return False
    if not any(isinstance(n, ast.FunctionDef) and n.name == "generate" for n in tree.body):
        return False
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(a.name not in MODULES for a in node.names):
            return False
        if isinstance(node, ast.ImportFrom) and (node.level or node.module not in MODULES or
                                                 any(a.name.startswith("_") or a.name == "*" for a in node.names)):
            return False
        if isinstance(node, ast.Name) and (node.id.startswith("_" * 2) or node.id in {
                "open", "exec", "eval", "compile", "input", "print", "getattr", "setattr", "delattr",
                "globals", "locals", "vars", "breakpoint", "help"}):
            return False
        if isinstance(node, ast.Attribute) and node.attr.startswith("_"):
            return False
    return True


@contextmanager
def input_generator(code, directory, prefix):
    """Prepare a bounded mathematical input constructor; yield a function producing bytes or None."""
    if not usable_source(code):
        yield None
        return
    with tempfile.TemporaryDirectory(prefix=prefix, dir=directory) as folder:
        base = Path(folder)
        family = base / "family.py"
        family.write_text(code, encoding="utf-8")
        launcher = base / "run_family.py"
        launcher.write_text(LAUNCH, encoding="utf-8")
        program = compile_program(str(launcher), str(base / "build"), "math_family")

        def generate(seed, scale, max_bytes, seconds):
            result = run(program, b"", tl=min(3, seconds), ml_mb=256,
                         args=(str(family), str(seed), str(scale), str(max_bytes)),
                         env={"PATH": os.defpath, "LANG": "C.UTF-8", "PYTHONNOUSERSITE": "1"})
            if result.ok and 0 < len(result.out) <= max_bytes:
                return result.out
            return None

        yield generate


def family_search(roles, sol):
    h = roles.h
    n = h.cfg.llm_hypotheses
    if n < 1 or not h.llm or h.cfg.targeted_seconds <= 0 or sol not in h.alive:
        return False
    judge = h.judge
    if judge.validator is None:
        return False
    key = h.key(sol)
    context = roles._ctx(sol, with_author=True)
    deadline = setting("HB_DEADLINE") or float("inf")
    workers = max(1, min(n, h.cfg.workers))
    cpu = threading.Semaphore(workers)
    seen = set()
    lock = threading.Lock()

    def evaluate(data):
        fingerprint = hashlib.sha256(data).digest()
        with lock:
            if fingerprint in seen:
                return False
            seen.add(fingerprint)
        if not judge.validate(data)[0]:
            return False
        author, _ = judge.author_ok(data)
        if author is None or sol not in h.alive:
            return False
        verdict, wrong = judge.verdict(sol, data, author)
        if verdict not in ("WA", "TLE"):
            return False
        if verdict == "TLE" and wrong.time < judge.tle_limit:
            return False
        fresh, why = judge.confirm(sol, data)
        return fresh == verdict and h.record(sol, data, fresh, "math_family", why)

    def search(lane):
        if time.time() >= deadline or sol not in h.alive:
            return
        prompt = context + "\n" + REQUEST.format(focus=FOCI[lane % len(FOCI)], limit=judge.max_input_bytes)
        text = h.llm.chat([{"role": "system", "content": "You construct mathematical inputs for olympiad judges."},
                           {"role": "user", "content": prompt}], sample=h.cfg.seed * n + lane, max_tokens=3500,
                          temperature=0.75, tag=f"{key}:math_review:family:{lane}")
        lang, code = extract_code(text)
        if lang != "py" or sol not in h.alive:
            return
        budget = min(deadline, time.time() + h.cfg.targeted_seconds)
        tested = 0
        with input_generator(code, roles.dir, f"math_family_{sol}_{lane}_") as generate:
            if generate is None:
                return
            for i in range(24):
                with cpu:
                    remaining = budget - time.time()
                    if remaining <= 0 or sol not in h.alive:
                        break
                    # Start just beyond the predicted transition, then cover a large, a near-boundary and a small case.
                    seed = h.cfg.seed + i // 4
                    scale = (2, 3, 1, 0)[i % 4]
                    data = generate(seed, scale, judge.max_input_bytes, remaining)
                    if data and sol in h.alive:
                        tested += 1
                        if evaluate(data):
                            break
        h.log.event("math_family", task=h.task.id, sol=sol, lane=lane, generated=tested, solved=sol not in h.alive)

    def one(lane):
        try:
            search(lane)
        except BudgetExceeded:
            raise
        except Exception as exc:
            h.log.event("error", task=h.task.id, sol=sol, where="math_family", lane=lane, err=repr(exc))

    with ThreadPoolExecutor(min(n, max(1, h.cfg.llm_parallel))) as pool:
        list(pool.map(one, range(n)))
    return sol not in h.alive
