"""Compile and run solutions and helper scripts in a subprocess.

Every run gets: a wall-clock timeout, CPU time and peak memory (when the OS lets
us measure them), the exit code and stdout. Secrets are stripped from the
environment of every child process.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
BUILD_DIR = REPO / "build"
IS_WIN = os.name == "nt"

CXX_FLAGS = ["-std=c++17", "-include", "cstdint"]
if IS_WIN:
    CXX_FLAGS.append("-static")

OUTPUT_CAP = 64 * 1024 * 1024  # stdout bigger than this is treated as a failure


def find_gpp() -> str | None:
    cand = os.environ.get("GPP") or shutil.which("g++")
    if cand:
        return cand
    default = Path.home() / "tools" / "mingw64" / "bin" / ("g++.exe" if IS_WIN else "g++")
    return str(default) if default.exists() else None


_SECRET_MARKERS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "QWEN", "OPENAI", "CREDENTIAL")


def clean_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not any(m in k.upper() for m in _SECRET_MARKERS)}
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("PYTHONPATH", None)
    return env


@dataclass
class RunResult:
    status: str  # OK | RE | TL | OL (output limit) | SE (could not start)
    stdout: bytes
    stderr: bytes
    returncode: int | None
    wall: float
    cpu: float | None
    mem_mb: float | None

    def short(self) -> str:
        cpu = f"{self.cpu:.2f}s" if self.cpu is not None else "?"
        mem = f"{self.mem_mb:.0f}MB" if self.mem_mb is not None else "?"
        return f"{self.status} rc={self.returncode} cpu={cpu} wall={self.wall:.2f}s mem={mem}"


# --------------------------------------------------------------------------- #
# Resource accounting on Windows (GetProcessTimes / GetProcessMemoryInfo).
# --------------------------------------------------------------------------- #
def _win_usage(handle) -> tuple[float | None, float | None]:
    try:
        import ctypes
        from ctypes import wintypes

        class FILETIME(ctypes.Structure):
            _fields_ = [("lo", wintypes.DWORD), ("hi", wintypes.DWORD)]

        class PMC(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        k32 = ctypes.windll.kernel32
        c, e, kt, ut = FILETIME(), FILETIME(), FILETIME(), FILETIME()
        cpu = None
        if k32.GetProcessTimes(wintypes.HANDLE(int(handle)), ctypes.byref(c), ctypes.byref(e),
                               ctypes.byref(kt), ctypes.byref(ut)):
            to_s = lambda ft: ((ft.hi << 32) | ft.lo) / 1e7
            cpu = to_s(kt) + to_s(ut)
        pmc = PMC()
        pmc.cb = ctypes.sizeof(PMC)
        mem = None
        if k32.K32GetProcessMemoryInfo(wintypes.HANDLE(int(handle)), ctypes.byref(pmc), pmc.cb):
            mem = max(pmc.PeakPagefileUsage, pmc.PeakWorkingSetSize) / 2**20
        return cpu, mem
    except Exception:
        return None, None


def _limits_preexec(cpu_s: float | None, mem_mb: float | None):
    def fn():
        import resource
        if cpu_s:
            lim = int(cpu_s) + 1
            resource.setrlimit(resource.RLIMIT_CPU, (lim, lim + 1))
        if mem_mb:
            b = int(mem_mb * 2**20)
            resource.setrlimit(resource.RLIMIT_AS, (b, b))
    return fn


def run(cmd: list[str], stdin: bytes, timeout: float, cwd: str | None = None,
        cpu_limit: float | None = None, mem_limit_mb: float | None = None) -> RunResult:
    """Run `cmd` with `stdin`. `timeout` is wall time; `cpu_limit` only applies on POSIX."""
    import time

    kwargs = dict(stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                  cwd=cwd, env=clean_env())
    if IS_WIN:
        kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
    else:
        kwargs["preexec_fn"] = _limits_preexec(cpu_limit, mem_limit_mb)
    t0 = time.perf_counter()
    try:
        p = subprocess.Popen(cmd, **kwargs)
    except OSError as e:
        return RunResult("SE", b"", str(e).encode(), None, 0.0, None, None)

    out_chunks: list[bytes] = []
    err_chunks: list[bytes] = []
    over = threading.Event()

    def pump_out():
        total = 0
        while True:
            b = p.stdout.read(1 << 16)
            if not b:
                break
            total += len(b)
            if total > OUTPUT_CAP:
                over.set()
                p.kill()
                break
            out_chunks.append(b)

    def pump_err():
        data = p.stderr.read()
        err_chunks.append(data[-4000:])

    def feed():
        try:
            p.stdin.write(stdin)
        except (BrokenPipeError, OSError):
            pass
        finally:
            try:
                p.stdin.close()
            except OSError:
                pass

    threads = [threading.Thread(target=f, daemon=True) for f in (pump_out, pump_err, feed)]
    for t in threads:
        t.start()
    timed_out = False
    try:
        p.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        p.kill()
        p.wait()
    wall = time.perf_counter() - t0
    for t in threads:
        t.join(timeout=5)

    cpu = mem = None
    if IS_WIN:
        cpu, mem = _win_usage(p._handle)  # handle stays open until Popen is collected
    rc = p.returncode
    if timed_out:
        status = "TL"
    elif over.is_set():
        status = "OL"
    elif rc != 0:
        status = "RE"
        if not IS_WIN and rc in (-24, -9) and cpu_limit:  # SIGXCPU / SIGKILL from RLIMIT_CPU
            status = "TL"
    else:
        status = "OK"
    return RunResult(status, b"".join(out_chunks), b"".join(err_chunks), rc, wall, cpu, mem)


# --------------------------------------------------------------------------- #
# Programs: a source file that can be turned into a command line.
# --------------------------------------------------------------------------- #
class CompileError(Exception):
    pass


_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def _lock_for(key: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())


def compile_cpp(src: Path, opt: str = "-O2") -> Path:
    gpp = find_gpp()
    if not gpp:
        raise CompileError("g++ not found: set GPP or install a compiler")
    data = src.read_bytes()
    key = hashlib.sha256(data + opt.encode() + " ".join(CXX_FLAGS).encode()).hexdigest()[:16]
    BUILD_DIR.mkdir(exist_ok=True)
    exe = BUILD_DIR / f"{src.stem}-{opt.strip('-')}-{key}{'.exe' if IS_WIN else ''}"
    with _lock_for(exe.name):
        if exe.exists():
            return exe
        # compile from an ASCII temp path: some toolchains dislike non-ASCII paths
        with tempfile.TemporaryDirectory() as td:
            tmp_src = Path(td) / "main.cpp"
            tmp_src.write_bytes(data)
            tmp_exe = Path(td) / exe.name
            r = subprocess.run([gpp, opt, *CXX_FLAGS, str(tmp_src), "-o", str(tmp_exe)],
                               capture_output=True, timeout=180)
            if r.returncode != 0:
                raise CompileError(r.stderr.decode(errors="replace")[-3000:])
            shutil.move(str(tmp_exe), exe)
    return exe


@dataclass
class Program:
    path: Path
    name: str

    @property
    def lang(self) -> str:
        return {".py": "py", ".cpp": "cpp", ".cc": "cpp", ".cxx": "cpp"}.get(self.path.suffix.lower(), "?")

    def command(self, opt: str = "-O2") -> list[str]:
        if self.lang == "py":
            return [sys.executable, "-I", "-X", "utf8", str(self.path)]
        if self.lang == "cpp":
            return [str(compile_cpp(self.path, opt))]
        raise CompileError(f"unsupported language: {self.path.name}")

    def run(self, stdin: bytes, timeout: float, opt: str = "-O2", **kw) -> RunResult:
        try:
            cmd = self.command(opt)
        except CompileError as e:
            return RunResult("CE", b"", str(e).encode()[-3000:], None, 0.0, None, None)
        with tempfile.TemporaryDirectory() as td:
            return run(cmd, stdin, timeout, cwd=td, **kw)


def run_script(path: Path, args: list[str], stdin: bytes = b"", timeout: float = 20.0) -> RunResult:
    """Run a helper Python script (generator, validator, checker) in isolation."""
    with tempfile.TemporaryDirectory() as td:
        # helper scripts may be model-written: run them under the sandbox guard
        boot = Path(__file__).with_name("sandbox_boot.py")
        return run([sys.executable, "-I", "-B", "-X", "utf8", str(boot), str(path), *args], stdin, timeout, cwd=td)
