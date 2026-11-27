from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from zipfile import ZipFile


@dataclass(frozen=True)
class Source:
    name: str
    code: str


@dataclass(frozen=True)
class Task:
    id: str
    statement: str
    reference: Source
    targets: dict[str, Source]
    samples: tuple[tuple[str, str], ...]

    @property
    def fingerprint(self) -> str:
        content = [self.id, self.statement, self.reference.name, self.reference.code]
        for name, source in sorted(self.targets.items()):
            content.extend((name, source.name, source.code))
        return hashlib.sha256("\0".join(content).encode()).hexdigest()


def extract_samples(statement: str) -> tuple[tuple[str, str], ...]:
    # Read fenced examples in statement order, with Russian or English headers.
    blocks = re.findall(r"(?ms)^([^\n`]+)\n\s*```[^\n]*\n(.*?)^```[ \t]*$", statement)
    pending = None
    samples = []
    for heading, payload in blocks:
        heading = heading.casefold()
        if re.search(r"\b(?:ввод|input)\b", heading):
            pending = payload
        elif pending is not None and re.search(r"\b(?:вывод|output)\b", heading):
            samples.append((pending, payload))
            pending = None
    return tuple(samples)


def load_tasks(archive: Path) -> list[Task]:
    tasks = []
    with ZipFile(archive) as pack:
        names = pack.namelist()
        if len(set(names)) != len(names):
            raise ValueError("duplicate member names in task archive")
        for name in names:
            match = re.fullmatch(r"(?P<task>[A-Za-z0-9_]+)/statement\.md", name)
            if not match:
                continue
            task = match["task"]
            pattern = re.compile(rf"{re.escape(task)}/({re.escape(task)}-(correct|[0-9]+)\.(?:py|cpp))")
            programs = {}
            for member in names:
                source = pattern.fullmatch(member)
                if source:
                    if source[2] in programs:
                        raise ValueError(f"duplicate program {task}-{source[2]}")
                    programs[source[2]] = Source(source[1], pack.read(member).decode("utf-8-sig"))
            reference = programs.pop("correct", None)
            if reference is None or not programs:
                raise ValueError(f"{task} needs a reference and at least one variant")
            statement = pack.read(name).decode("utf-8-sig").replace("\r\n", "\n")
            tasks.append(Task(task, statement, reference,
                              {f"{task}-{n}": source for n, source in programs.items()},
                              extract_samples(statement)))
    if not tasks:
        raise ValueError("no task folders found in archive")
    return sorted(tasks, key=lambda task: (0, int(task.id)) if task.id.isdecimal() else (1, task.id))

