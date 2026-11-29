"""Compile and run solutions/generators with time & memory limits.

Each run gets its own temp files for stdin/stdout (no pipe deadlocks on big tests)
and CPU time is taken from os.wait4 rusage of that exact child (thread-safe).
"""
import hashlib
import os
import resource
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass

from .config import setting

LANG_BY_EXT = {
    ".cpp": "cpp", ".cc": "cpp", ".cxx": "cpp", ".c++": "cpp", ".c": "c",
    ".py": "py", ".py3": "py", ".java": "java",
}


def detect_lang(path, text=None):
    ext = os.path.splitext(path)[1].lower()
    if ext in LANG_BY_EXT:
        return LANG_BY_EXT[ext]
    text = text if text is not None else open(path, encoding="utf-8", errors="replace").read()
    if "#include" in text:
        return "cpp"
    if "public static void main" in text:
        return "java"
    return "py"


class CompileError(Exception):
    pass


@dataclass
class Program:
    name: str
    lang: str
    cmd: list           # argv to execute
    src: str            # source path


@dataclass
class RunResult:
    status: str         # OK | RE | TLE | MLE
    out: bytes
    time: float         # CPU seconds (user+sys)
    wall: float
    rc: int
    err: bytes

    @property
    def ok(self):
        return self.status == "OK"


def compile_program(src_path, build_dir, name=None, sanitize=False):
    """Returns Program. Binaries are cached by source hash."""
    os.makedirs(build_dir, exist_ok=True)
    with open(src_path, encoding="utf-8", errors="replace") as source:
        text = source.read()
    lang = detect_lang(src_path, text)
    h = hashlib.sha1((text + str(sanitize)).encode()).hexdigest()[:12]
    name = name or os.path.basename(src_path)
    if lang in ("cpp", "c"):
        exe = os.path.join(build_dir, f"{h}.bin")
        if not os.path.exists(exe):
            ext = ".cpp" if lang == "cpp" else ".c"
            tmp_src = os.path.join(build_dir, h + ext)
            with open(tmp_src, "w") as f:
                f.write(text)
            if lang == "cpp":
                cmd = ["g++", "-std=c++17", "-O2", "-pipe", "-o", exe, tmp_src]   # the judge's flags
            else:
                cmd = ["gcc", "-O2", "-std=gnu11", "-pipe", "-o", exe, tmp_src, "-lm"]
            if sanitize:
                cmd[1:1] = ["-g", "-fsanitize=address,undefined", "-D_GLIBCXX_DEBUG"]
            p = subprocess.run(cmd, capture_output=True, timeout=120)
            if p.returncode != 0:
                # fallback: GNU dialect (model-written helpers sometimes rely on extensions)
                cmd = [c if not c.startswith("-std=") else ("-std=gnu++17" if lang == "cpp" else c) for c in cmd]
                p = subprocess.run(cmd, capture_output=True, timeout=120)
                if p.returncode != 0 and lang == "cpp":   # last resort: C++20 (e.g. aggregate init with parentheses)
                    cmd = [c if not c.startswith("-std=") else "-std=gnu++20" for c in cmd]
                    p = subprocess.run(cmd, capture_output=True, timeout=120)
                if p.returncode != 0:
                    raise CompileError(p.stderr.decode(errors="replace")[:3000])
        return Program(name, lang, [exe], src_path)
    if lang == "java":
        jdir = os.path.join(build_dir, f"java_{h}")
        if not os.path.exists(os.path.join(jdir, ".ok")):
            os.makedirs(jdir, exist_ok=True)
            import re
            m = re.search(r"public\s+(?:final\s+)?class\s+(\w+)", text)
            cls = m.group(1) if m else "Main"
            with open(os.path.join(jdir, cls + ".java"), "w") as f:
                f.write(text)
            p = subprocess.run(["javac", "-encoding", "UTF-8", cls + ".java"], cwd=jdir, capture_output=True, timeout=180)
            if p.returncode != 0:
                raise CompileError(p.stderr.decode(errors="replace")[:3000])
            open(os.path.join(jdir, ".cls"), "w").write(cls)
            open(os.path.join(jdir, ".ok"), "w").write("1")
        cls = open(os.path.join(jdir, ".cls")).read()
        return Program(name, "java", ["java", "-Xss256m", "-Xmx1g", "-cp", jdir, cls], src_path)
    # python
    py = os.path.join(build_dir, f"{h}.py")
    if not os.path.exists(py):
        with open(py, "w") as f:
            f.write(text)
    interp = shutil.which("pypy3") if setting("HB_USE_PYPY") else None
    return Program(name, "py", [interp or "python3", "-B", py], src_path)


def _limits(ml_mb, stack_mb, lang):
    def fn():
        os.setsid()
        if lang not in ("java",):  # JVM reserves lots of virtual memory
            b = ml_mb * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_AS, (b, b))
        try:
            s = stack_mb * 1024 * 1024
            hard = resource.getrlimit(resource.RLIMIT_STACK)[1]
            if hard != resource.RLIM_INFINITY:
                s = min(s, hard)
            resource.setrlimit(resource.RLIMIT_STACK, (s, hard))
        except (ValueError, OSError):
            pass
    return fn


# Server-like environment. Python >= 3.11 limits int<->str conversion to 4300 digits; the judge does not
# Disable the local conversion cap when comparing programs under the contest configuration.
_RUN_ENV = dict(os.environ, PYTHONINTMAXSTRDIGITS="0", LANG="C.UTF-8")   # as published by the organisers
# "Strict" alternative environment: CPython defaults (4300-digit int<->str limit). The judge's exact setup is
# unknown, so inputs that break a solution only here become server-checked CANDIDATES, not hacks.
STRICT_ENV = {k: v for k, v in os.environ.items() if k != "PYTHONINTMAXSTRDIGITS"}


def run(prog: Program, inp: bytes, tl: float, ml_mb: int = 256, stack_mb: int = 256, args=(), env=None) -> RunResult:
    """tl = CPU time limit in seconds; wall-clock kill at max(tl*2, tl+1)."""
    with tempfile.TemporaryFile() as fin, tempfile.TemporaryFile() as fout, tempfile.TemporaryFile() as ferr:
        fin.write(inp)
        fin.seek(0)
        t0 = time.monotonic()
        p = subprocess.Popen(list(prog.cmd) + list(args), stdin=fin, stdout=fout, stderr=ferr, env=env or _RUN_ENV,
                             preexec_fn=_limits(ml_mb + (64 if prog.lang == "py" else 0), stack_mb, prog.lang))
        killed = {"v": False}

        def killer():
            killed["v"] = True
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

        timer = threading.Timer(max(tl * 2, tl + 1.0), killer)
        timer.start()
        try:
            _, status, ru = os.wait4(p.pid, 0)
        finally:
            timer.cancel()
        p.returncode = os.waitstatus_to_exitcode(status)
        wall = time.monotonic() - t0
        cpu = ru.ru_utime + ru.ru_stime
        maxrss_mb = ru.ru_maxrss / 1024
        fout.seek(0)
        out = fout.read()
        ferr.seek(0)
        err = ferr.read()[-4000:]
    rc = p.returncode
    if killed["v"] or cpu > tl:
        st = "TLE"
    elif prog.lang != "java" and maxrss_mb > ml_mb:
        st = "MLE"
    elif rc != 0:
        st = "RE"
    else:
        st = "OK"
    return RunResult(st, out, cpu, wall, rc, err)
