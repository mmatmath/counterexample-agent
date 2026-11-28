from __future__ import annotations

import ast
import difflib
import hashlib
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from .pack import Source


@dataclass(frozen=True)
class Run:
    status: str
    stdout: str
    elapsed: float
    returncode: int | None = None
    cpu_seconds: float | None = None


if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    _process_times = ctypes.WinDLL("kernel32").GetProcessTimes
    _process_times.argtypes = (wintypes.HANDLE, *([ctypes.POINTER(wintypes.FILETIME)] * 4))
    _process_times.restype = wintypes.BOOL

    def process_cpu(proc: subprocess.Popen) -> float | None:
        stamps = [wintypes.FILETIME() for _ in range(4)]
        if _process_times(int(proc._handle), *(ctypes.byref(stamp) for stamp in stamps)):
            return sum((stamp.dwHighDateTime << 32) + stamp.dwLowDateTime for stamp in stamps[2:]) / 10**7
        return None
else:
    def process_cpu(proc: subprocess.Popen) -> float | None:
        return None


def process_env() -> dict[str, str]:
    # Organizer programs need the toolchain and locale but not agent credentials.
    names = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "TEMP", "TMP",
             "TMPDIR", "LANG", "LC_ALL", "LD_LIBRARY_PATH", "INCLUDE", "LIB", "LIBPATH"}
    return {key: val for key, val in os.environ.items() if key.upper() in names}


def invoke(command: list[str], data: str, cwd: Path, timeout: float, limit: int) -> Run:
    started = time.monotonic()
    with tempfile.TemporaryFile() as stdin:
        stdin.write(data.encode())
        stdin.seek(0)
        with subprocess.Popen(command, cwd=cwd, env=process_env(), stdin=stdin, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, start_new_session=os.name == "posix") as proc:
            output = bytearray()
            overflow = threading.Event()

            def stop():
                try:
                    if os.name == "posix":
                        os.killpg(proc.pid, signal.SIGKILL)
                    else:
                        proc.kill()
                except (ProcessLookupError, PermissionError):
                    pass

            def collect():
                while chunk := proc.stdout.read1(8192):
                    remaining = limit - len(output)
                    output.extend(chunk[:remaining])
                    if len(chunk) > remaining:
                        overflow.set()
                        stop()
                        break

            reader = threading.Thread(target=collect, daemon=True)
            reader.start()
            status = "ok"
            try:
                proc.wait(timeout=timeout)
                if proc.returncode:
                    status = "re"
            except subprocess.TimeoutExpired:
                status = "timeout"
                stop()
                proc.wait()
            reader.join(timeout=0.5)
            if reader.is_alive():
                stop()
                reader.join(timeout=0.5)
                status = "timeout"
            if overflow.is_set():
                status = "output_limit"
            return Run(status, output.decode("utf-8", errors="replace"), time.monotonic() - started,
                       proc.returncode, process_cpu(proc))


class Runner:
    def __init__(self, build: Path, compiler: str, timeout: float, includes: tuple[str, ...] = ()):
        self.build, self.timeout = build.resolve(), timeout
        self.build.mkdir(parents=True, exist_ok=True)
        self.compiler = shutil.which(compiler)
        self.includes = includes
        self.prlimit = shutil.which("prlimit") if sys.platform.startswith("linux") else None
        self.deadline = float("inf")

    def prepare(self, source: Source) -> list[str]:
        compiler = self.compiler or ""
        version = Path(compiler).stat().st_mtime_ns if compiler else 0
        digest = hashlib.sha256("\0".join((source.name, source.code, compiler, str(version), "cpp17-O2",
                                            *self.includes)).encode()).hexdigest()
        directory = self.build / digest
        directory.mkdir(exist_ok=True)
        file = directory / source.name
        if file.suffix == ".py":
            if not file.exists():
                self.write_atomic(file, source.code)
            return [sys.executable, "-I", str(file)]
        if not compiler:
            raise OSError("C++ compiler unavailable; provide --cxx")
        output = directory / ("program.exe" if os.name == "nt" else "program")
        if not output.is_file():
            with tempfile.TemporaryDirectory(dir=directory) as work:
                build_file = Path(work) / source.name
                build_file.write_text(source.code, encoding="utf-8")
                binary = Path(work) / output.name
                flags = [argument for header in self.includes for argument in ("-include", header)]
                remaining = self.deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("wall budget exhausted before C++ build")
                try:
                    result = subprocess.run([compiler, "-std=c++17", "-O2", *flags, str(build_file), "-o", str(binary)],
                                            cwd=work, env=process_env(), capture_output=True, timeout=min(45, remaining))
                except subprocess.TimeoutExpired:
                    detail = "wall budget exhausted during C++ build" if remaining < 45 else "C++ build exceeded 45 seconds"
                    raise TimeoutError(detail) from None
                if result.returncode:
                    raise OSError("compile: " + result.stderr.decode(errors="replace")[:500])
                try:
                    os.replace(binary, output)
                except PermissionError:
                    if not output.is_file():
                        raise
        return [str(output)]

    @staticmethod
    def write_atomic(path: Path, text: str) -> None:
        with tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", newline="\n", delete=False) as tmp:
            temporary = Path(tmp.name)
            tmp.write(text)
        try:
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    def run(self, command: list[str], raw: str, cwd: Path, timeout: float | None = None) -> Run:
        wall = timeout if timeout is not None else self.timeout
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            return Run("deadline", "", 0)
        if self.prlimit:
            command = [self.prlimit, "--as=268435456", f"--cpu={int(wall) + 2}",
                       "--fsize=2097152", "--nofile=64", "--", *command]
        run = invoke(command, raw, cwd, min(wall, remaining), 2 * 1024 * 1024)
        if run.status == "timeout" and remaining < wall:
            return Run("deadline", run.stdout, run.elapsed, run.returncode, run.cpu_seconds)
        return run


def hints(program: Source) -> list[int]:
    def candidates(value):
        return (value - 1, value, value + 1) if -10**12 <= value <= 10**12 else ()

    values = set()
    if program.name.endswith(".py"):
        try:
            root = ast.parse(program.code)
        except SyntaxError:
            return []
        for node in ast.walk(root):
            if isinstance(node, (ast.Compare, ast.For, ast.While)):
                condition = node.iter if isinstance(node, ast.For) else node.test if isinstance(node, ast.While) else node
                for expr in ast.walk(condition):
                    if isinstance(expr, ast.Constant) and type(expr.value) is int:
                        values.update(candidates(expr.value))
                    elif isinstance(expr, ast.UnaryOp) and isinstance(expr.op, ast.USub) and isinstance(expr.operand, ast.Constant) and type(expr.operand.value) is int:
                        values.update(candidates(-expr.operand.value))
    else:
        try:
            from tree_sitter import Language, Parser
            import tree_sitter_cpp
            source = program.code.encode()
            stack = [Parser(Language(tree_sitter_cpp.language())).parse(source).root_node]
            conditions = []
            while stack:
                node = stack.pop()
                if node.type in {"if_statement", "while_statement", "for_statement", "switch_statement"}:
                    part = node.child_by_field_name("condition")
                    if part:
                        conditions.append(source[part.start_byte:part.end_byte].decode(errors="ignore"))
                stack.extend(node.named_children)
        except ImportError:
            conditions = re.findall(r"(?:if|while|for)\s*\(([^)]+)\)", program.code)
        for condition in conditions:
            for literal in re.findall(r"(?<![\w.])-?\b[0-9][0-9']*\b(?!\.)", condition):
                values.update(candidates(int(literal.replace("'", ""))))
    return sorted(values, key=lambda value: (abs(value), value))[:20]


def compare_sources(reference: Source, alternative: Source) -> dict:
    gold_hints, candidate_hints = set(hints(reference)), set(hints(alternative))
    comparison = {
        "reference_only_thresholds": sorted(gold_hints - candidate_hints),
        "candidate_only_thresholds": sorted(candidate_hints - gold_hints),
    }
    if (Path(reference.name).suffix != Path(alternative.name).suffix
            or len(reference.code) + len(alternative.code) > 32000):
        return comparison

    def body(program: Source) -> list[str]:
        return [line.strip() for line in program.code.splitlines()
                if line.strip() not in {"", "{", "}"}
                and not line.strip().startswith(("#include", "using namespace "))]

    left, right = body(reference), body(alternative)
    similarity = difflib.SequenceMatcher(a=left, b=right).ratio() if left and right else 0.0
    comparison["line_similarity"] = round(similarity, 2)
    if similarity >= 0.35:
        changes = "\n".join(difflib.unified_diff(left, right, "reference", "candidate", n=1, lineterm=""))
        comparison["diff"] = changes[:2200]
        comparison["diff_truncated"] = len(changes) > 2200
    return comparison
