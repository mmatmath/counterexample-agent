"""Load one problem folder: statement, limits, samples, reference and solutions.

Expected layout (as in the contest archive):
    <dir>/statement.md
    <dir>/<t>-correct.<ext>     reference
    <dir>/<t>-<s>.<ext>         solutions to break
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from .runner import Program

SRC_EXT = {".py", ".cpp", ".cc", ".cxx"}


@dataclass
class Problem:
    tid: str
    dir: Path
    statement: str
    time_limit: float
    memory_mb: int
    reference: Program
    solutions: dict[str, Program]           # solution id ("1".."5") -> program
    samples: list[tuple[str, str]] = field(default_factory=list)
    input_limit: int | None = None            # bytes, if the statement states a total input size limit

    def hack_name(self, sid: str) -> str:
        return f"{self.tid}-{sid}.in"


def _parse_time_limit(text: str) -> float:
    # first stated limit wins (the stage-specific line comes first in the archive)
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:секунд|сек\b|с\b|seconds?|s\b)", text, re.I)
    return float(m.group(1).replace(",", ".")) if m else 2.0


def _parse_memory(text: str) -> int:
    m = re.search(r"(\d+)\s*(?:МиБ|МБ|Мб|MiB|MB)", text, re.I)
    return int(m.group(1)) if m else 256


_UNITS = {"б": 1, "байт": 1, "b": 1, "bytes": 1, "кб": 1000, "kb": 1000, "кбайт": 1000, "kib": 1024,
          "мб": 10**6, "mb": 10**6, "мбайт": 10**6, "mib": 2**20, "мегабайт": 10**6}


def _parse_input_limit(text: str) -> int | None:
    """'Размер входа не превышает 1 Мб' -> 1_000_000 (strictest reading: decimal units)."""
    m = re.search(r"(?:размер|объ[её]м|size)\s+(?:вход\w*|входного файла|входных данных|of (?:the )?input)"
                  r"[^\n.]{0,40}?(\d+(?:[.,]\d+)?)\s*(мегабайт|мбайт|кбайт|байт|mib|kib|мб|кб|mb|kb|bytes|б|b)(?![a-zа-я])",
                  text, re.I)
    if not m:
        return None
    return int(float(m.group(1).replace(",", ".")) * _UNITS[m.group(2).lower()])


_IN_LABEL = re.compile(r"(ввод|input|входн)", re.I)
_OUT_LABEL = re.compile(r"(вывод|output|выходн)", re.I)


def parse_samples(text: str) -> list[tuple[str, str]]:
    """Pair fenced code blocks labelled as input/output by the nearest preceding line."""
    blocks: list[tuple[str, str]] = []  # (kind, content)
    lines = text.splitlines()
    i = 0
    last_label = ""
    while i < len(lines):
        line = lines[i]
        if line.strip().startswith("```"):
            j = i + 1
            body = []
            while j < len(lines) and not lines[j].strip().startswith("```"):
                body.append(lines[j])
                j += 1
            content = "\n".join(body).strip("\n") + "\n"
            if _OUT_LABEL.search(last_label):
                blocks.append(("out", content))
            elif _IN_LABEL.search(last_label):
                blocks.append(("in", content))
            i = j + 1
            last_label = ""
            continue
        if line.strip():
            last_label = line
        i += 1
    samples = []
    pending = None
    for kind, content in blocks:
        if kind == "in":
            pending = content
        elif pending is not None:
            samples.append((pending, content))
            pending = None
    return samples


def load_problem(d: Path) -> Problem:
    d = Path(d).resolve()
    statement = (d / "statement.md").read_text(encoding="utf-8")
    tid = d.name
    reference = None
    solutions: dict[str, Program] = {}
    for f in sorted(d.iterdir()):
        if f.suffix.lower() not in SRC_EXT:
            continue
        m = re.fullmatch(r"(.+?)-(.+)", f.stem)
        if not m:
            continue
        sid = m.group(2)
        if sid.lower() in ("correct", "ref", "reference", "main"):
            reference = Program(f, f.stem)
        else:
            solutions[sid] = Program(f, f.stem)
    if reference is None:
        raise FileNotFoundError(f"no reference (*-correct.*) in {d}")
    solutions = dict(sorted(solutions.items(), key=lambda kv: (len(kv[0]), kv[0])))
    return Problem(tid, d, statement, _parse_time_limit(statement), _parse_memory(statement),
                   reference, solutions, parse_samples(statement), _parse_input_limit(statement))


def list_problems(root: Path) -> list[Path]:
    dirs = [p for p in Path(root).iterdir() if p.is_dir() and (p / "statement.md").exists()]
    return sorted(dirs, key=lambda p: (len(p.name), p.name))
