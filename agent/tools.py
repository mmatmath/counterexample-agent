"""Per-problem helper scripts (gen.py / validate.py / checker.py) and judging.

Script contracts (the same for hand-written and model-written scripts):
    python gen.py SEED MODE         MODE in {small, edge, max}; prints one test to stdout
    python validate.py < test       exit 0 if valid, else exit 1 and a reason on stderr
    python checker.py IN OUT REF    exit 0 if OUT is a correct answer, else exit 1
checker.py is optional: without it outputs are compared token by token.
"""
from __future__ import annotations

import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .runner import REPO, run_script

WORK = Path(os.environ.get("AGENT_WORK", REPO / "work")).resolve()
MANUAL = REPO / "manual"
MODES = ("small", "edge", "max")


@dataclass
class Tools:
    dir: Path
    source: str                      # manual | llm
    gen: Path
    validate: Path
    checker: Path | None
    disabled: tuple[str, ...] = ()     # generator modes switched off by author.py

    def generate(self, seed: int, mode: str, timeout: float = 20.0) -> tuple[bytes | None, str]:
        r = run_script(self.gen, [str(seed), mode], timeout=timeout)
        if r.status != "OK" or not r.stdout.strip():
            return None, f"gen {r.short()}: {r.stderr.decode(errors='replace')[-500:]}"
        return normalize(r.stdout), ""

    def is_valid(self, test: bytes, timeout: float = 30.0) -> tuple[bool, str]:
        r = run_script(self.validate, [], stdin=test, timeout=timeout)
        if r.status == "OK":
            return True, ""
        return False, (r.stderr.decode(errors="replace").strip()[-500:] or r.short())

    def judge(self, test: bytes, out: bytes, ref_out: bytes) -> tuple[bool, str]:
        """True if `out` is an accepted answer for `test`."""
        if self.checker is None:
            a, b = out.split(), ref_out.split()
            if a == b:
                return True, ""
            k = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
            got = a[k].decode(errors="replace")[:30] if k < len(a) else "<eof>"
            exp = b[k].decode(errors="replace")[:30] if k < len(b) else "<eof>"
            return False, f"token {k + 1}: expected {exp}, got {got}"
        with tempfile.TemporaryDirectory() as td:
            paths = []
            for name, data in (("in.txt", test), ("out.txt", out), ("ref.txt", ref_out)):
                p = Path(td) / name
                p.write_bytes(data)
                paths.append(str(p))
            r = run_script(self.checker, paths, timeout=60)
        if r.status == "OK":
            return True, ""
        return False, r.stderr.decode(errors="replace").strip()[-300:] or r.short()


def normalize(data: bytes) -> bytes:
    """Unix newlines, no trailing spaces on lines, exactly one final newline."""
    text = data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    lines = [ln.rstrip(b" \t") for ln in text.split(b"\n")]
    while lines and lines[-1] == b"":
        lines.pop()
    return b"\n".join(lines) + b"\n"


def work_dir(tid: str) -> Path:
    d = WORK / tid
    d.mkdir(parents=True, exist_ok=True)
    return d


def _from_dir(d: Path, source: str) -> Tools | None:
    gen, val = d / "gen.py", d / "validate.py"
    if not (gen.exists() and val.exists()):
        return None
    chk = d / "checker.py"
    disabled = ()
    if (d / "modes.json").exists():
        import json
        disabled = tuple(json.loads((d / "modes.json").read_text(encoding="utf-8")).get("disabled", []))
    return Tools(d, source, gen, val, chk if chk.exists() else None, disabled)


def load_tools(tid: str, prefer: str = "auto") -> Tools | None:
    """prefer: manual | llm | auto (manual if it exists, else previously authored llm tools)."""
    manual = _from_dir(MANUAL / tid, "manual")
    llm = _from_dir(WORK / tid / "llm", "llm")
    if prefer == "manual":
        return manual
    if prefer == "llm":
        return llm
    return manual or llm


def install_llm_tools(tid: str, files: dict[str, str]) -> Tools:
    d = WORK / tid / "llm"
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    for name, code in files.items():
        (d / name).write_text(code, encoding="utf-8")
    t = _from_dir(d, "llm")
    assert t is not None
    return t
