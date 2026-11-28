"""Coverage-guided fuzzing of a wrong solution (AFL-style, CPU only, no LLM).

C++: compiled with gcc -fsanitize-coverage=trace-pc and a tiny runtime that hashes (prev_pc, pc) edges into a
64 KiB map and dumps it at exit (HB_COV_OUT). Python: sys.settrace line edges hashed into the same kind of map.
Features = (edge, hit-count bucket), like AFL. Inputs that reach NEW features of the wrong solution stay in the
queue and are mutated further; every valid mutant is also checked as a hack.
"""
import os
import random
import re
import subprocess
import tempfile
import threading

from .execute import Program, run

MAPSZ = 65536
RT_C = r"""
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#define MAPSZ 65536
static unsigned char cov_map[MAPSZ];
static uintptr_t prev_loc;
void __sanitizer_cov_trace_pc(void) {
    uintptr_t cur = (uintptr_t)__builtin_return_address(0);
    cur = (cur >> 4) ^ (cur << 8);
    unsigned char *c = &cov_map[(cur ^ prev_loc) & (MAPSZ - 1)];
    if (*c < 255) (*c)++;
    prev_loc = cur >> 1;
}
static void dump(void) {
    const char *p = getenv("HB_COV_OUT");
    if (!p) return;
    FILE *f = fopen(p, "wb");
    if (f) { fwrite(cov_map, 1, MAPSZ, f); fclose(f); }
}
__attribute__((constructor)) static void init(void) { atexit(dump); }
"""
PY_TRACER = r"""import sys, runpy, os
src = sys.argv[1]
m = bytearray(65536); prev = [0]
n = [0]
def tr(frame, event, arg):
    if frame.f_code.co_filename != src:
        return None
    n[0] += 1
    if n[0] > 300000:          # long loops: keep the first 300k line events, then run at full speed
        sys.settrace(None)
        return None
    if event == "line":
        cur = (frame.f_lineno * 2654435761) & 0xFFFF
        i = (cur ^ prev[0]) & 0xFFFF
        if m[i] < 255: m[i] += 1
        prev[0] = cur >> 1
    return tr
def dump():
    p = os.environ.get("HB_COV_OUT")
    if p:
        open(p, "wb").write(bytes(m))
import atexit; atexit.register(dump)
sys.argv = [src]
sys.settrace(tr)
runpy.run_path(src, run_name="__main__")
"""
_lock = threading.Lock()


def instrument(prog, build_dir):
    """Coverage-instrumented copy of a C++ or Python Program, or None."""
    os.makedirs(build_dir, exist_ok=True)
    if prog.lang == "cpp":
        rt_o = os.path.join(build_dir, "cov_rt.o")
        with _lock:
            if not os.path.exists(rt_o):
                c = os.path.join(build_dir, "cov_rt.c")
                open(c, "w").write(RT_C)
                subprocess.run(["gcc", "-O2", "-c", c, "-o", rt_o], check=True, capture_output=True)
        exe = os.path.join(build_dir, f"cov_{os.path.basename(prog.cmd[0])}")
        if not os.path.exists(exe):
            src = prog.cmd[0][:-4] + ".cpp" if prog.cmd[0].endswith(".bin") else prog.src
            src = src if os.path.exists(src) else prog.src
            for std in ("-std=gnu++20", "-std=gnu++17"):
                r = subprocess.run(["g++", "-O1", std, "-fsanitize-coverage=trace-pc", "-x", "c++", src, "-x", "none",
                                    rt_o, "-o", exe], capture_output=True, timeout=180)
                if r.returncode == 0:
                    break
            else:
                return None
        return Program(prog.name + "_cov", "cpp", [exe], prog.src)
    if prog.lang == "py":
        tr = os.path.join(build_dir, "cov_tracer.py")
        with _lock:
            if not os.path.exists(tr):
                open(tr, "w").write(PY_TRACER)
        return Program(prog.name + "_cov", "py", ["python3", tr, os.path.abspath(prog.cmd[-1])], prog.src)
    return None


def _bucket(c):
    return 0 if c == 1 else 1 if c == 2 else 2 if c <= 3 else 3 if c <= 7 else 4 if c <= 15 else 5 if c <= 31 else 6 if c <= 127 else 7


def features(cov_prog, inp, tl, ml_mb):
    with tempfile.NamedTemporaryFile(delete=False) as f:
        path = f.name
    try:
        env = dict(os.environ, HB_COV_OUT=path)
        r = run(cov_prog, inp, tl=tl, ml_mb=ml_mb, env=env)
        data = open(path, "rb").read() if os.path.getsize(path) else b""
        return {(i, _bucket(c)) for i, c in enumerate(data) if c}, r
    finally:
        os.unlink(path)


_NUM = re.compile(rb"-?\d+")


def mutate(b, rnd, vocab):
    """Token-level integer mutations (small / boundary / +-1 / seen values) and line-level ops."""
    lines = b.split(b"\n")
    op = rnd.random()
    if op < 0.12 and len(lines) > 2:                       # duplicate a line
        i = rnd.randrange(len(lines) - 1)
        lines.insert(i, lines[i]); return b"\n".join(lines)
    if op < 0.22 and len(lines) > 2:                       # delete a line
        del lines[rnd.randrange(len(lines) - 1)]; return b"\n".join(lines)
    if op < 0.30 and len(lines) > 3:                       # swap two lines
        i, j = rnd.randrange(len(lines) - 1), rnd.randrange(len(lines) - 1)
        lines[i], lines[j] = lines[j], lines[i]; return b"\n".join(lines)
    toks = list(_NUM.finditer(b))
    if not toks:
        return None
    out, last = [], 0
    k = max(1, int(len(toks) * rnd.choice((0.05, 0.2, 0.5))))
    pick = set(rnd.sample(range(len(toks)), min(k, len(toks))))
    for i, m in enumerate(toks):
        v = int(m.group())
        if i in pick:
            x = rnd.random()
            v = (rnd.randint(0, 5) if x < 0.3 else rnd.choice(vocab) if x < 0.55 else v + rnd.choice((-1, 1))
                 if x < 0.8 else rnd.randint(0, max(2, 2 * abs(v))))
        out.append(b[last:m.start()] + str(v).encode())
        last = m.end()
    out.append(b[last:])
    return b"".join(out)
