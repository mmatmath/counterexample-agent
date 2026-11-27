from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from .pack import Source, Task
from .runner import Runner


def judge_source(directory: Path, name: str) -> Source:
    files = [p for p in (directory / f"{name}.py", directory / f"{name}.cpp") if p.is_file()]
    if len(files) != 1:
        raise ValueError(f"{directory.name} needs exactly one {name}.py or {name}.cpp")
    file = files[0]
    code = file.read_text(encoding="utf-8-sig")
    if file.suffix == ".cpp" and re.search(r'^\s*#\s*include\s*[<"]testlib\.h[>"]', code, re.M):
        header = next((path for path in (directory / "testlib.h", directory.parent / "testlib.h")
                       if path.is_file()), None)
        if header is None:
            raise ValueError("testlib.h is missing from the judge directory")
        prefix = "#if !defined(FOR_WINDOWS) && !defined(FOR_LINUX)\n#define FOR_LINUX\n#endif\n"
        code = re.sub(r'^\s*#\s*include\s*[<"]testlib\.h[>"]',
                      lambda _: prefix + header.read_text(encoding="utf-8-sig") + "\n", code, count=1, flags=re.M)
    return Source(file.name, code)


def verify_witnesses(tasks: list[Task], report: Path, judges: Path, runner: Runner) -> dict:
    source = json.loads(report.read_text(encoding="utf-8"))
    by_id = {task.id: task for task in tasks}
    results = []
    for item in source["tasks"]:
        task = by_id.get(item["task"])
        if task is None or (item.get("task_hash") and item["task_hash"] != task.fingerprint):
            raise ValueError(f"archive does not match report for task {item['task']}")
        found = item["findings"]
        result = {"task": task.id, "targets": len(task.targets), "witnesses": {}}
        results.append(result)
        if not found:
            continue
        try:
            validator = runner.prepare(judge_source(judges / task.id, "validator"))
            checker = runner.prepare(judge_source(judges / task.id, "checker"))
            reference = runner.prepare(task.reference)
        except (ValueError, OSError) as error:
            result["judge_error"] = str(error)
            result["witnesses"] = dict.fromkeys(found, "judge_unavailable")
            continue
        with TemporaryDirectory(prefix="contest-verification-") as work:
            cwd = Path(work)
            for name, witness in found.items():
                try:
                    if name not in task.targets:
                        raise ValueError(f"unknown program {name}")
                    raw = Path(witness["input"]).read_text(encoding="utf-8")
                    program = runner.prepare(task.targets[name])
                    result["witnesses"][name] = check_case(raw, runner, cwd, validator, checker, reference, program)
                except (ValueError, OSError):
                    result["witnesses"][name] = "execution_error"
    counts = Counter(status for result in results for status in result["witnesses"].values())
    macro = sum(sum(s in {"confirmed_wa", "confirmed_re"} for s in t["witnesses"].values()) / t["targets"]
                for t in results) / len(results) if results else 0.0
    return {"source_report": str(report.resolve()), "counts": counts,
            "confirmed": counts["confirmed_wa"] + counts["confirmed_re"],
            "targets": sum(t["targets"] for t in results), "mean_per_task": macro, "tasks": results}


def check_case(raw: str, runner: Runner, cwd: Path, validator: list[str], checker: list[str],
               reference: list[str], program: list[str]) -> str:
    checked_input = runner.run(validator, raw, cwd)
    if checked_input.status != "ok":
        return "invalid_input" if checked_input.status == "re" else "validator_error"
    expected = runner.run(reference, raw, cwd)
    if expected.status != "ok":
        return "reference_error"
    input_file, actual_file, expected_file = (cwd / name for name in ("input", "output", "answer"))
    input_file.write_bytes(raw.encode())
    expected_file.write_bytes(expected.stdout.encode())
    actual_file.write_bytes(expected.stdout.encode())
    args = [*checker, str(input_file), str(actual_file), str(expected_file)]
    if runner.run(args, "", cwd).status != "ok":
        return "reference_rejected"
    actual = runner.run(program, raw, cwd)
    if actual.status == "re":
        return "confirmed_re"
    if actual.status != "ok":
        return "timing_or_output_only"
    actual_file.write_bytes(actual.stdout.encode())
    verdict = runner.run(args, "", cwd)
    if verdict.status == "ok":
        return "valid_output" if actual.stdout.split() == expected.stdout.split() else "valid_alternative"
    if verdict.status == "re" and verdict.returncode in (1, 2):
        return "confirmed_wa"
    return "checker_error"
