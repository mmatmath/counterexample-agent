from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory

from .pack import Source, Task
from .runner import Runner


CONFIRMED = {"confirmed_wa", "confirmed_re"}
FALSE_POSITIVE = {"invalid_input", "valid_output", "valid_alternative"}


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
    by_family = defaultdict(Counter)
    audit_by_family = defaultdict(Counter)
    for item in source["tasks"]:
        task = by_id.get(item["task"])
        if task is None or (item.get("task_hash") and item["task_hash"] != task.fingerprint):
            raise ValueError(f"archive does not match report for task {item['task']}")
        found = item["findings"]
        audit = item.get("input_audit", [])
        result = {"task": task.id, "targets": len(task.targets), "witnesses": {}, "witness_details": {}}
        results.append(result)
        if not found and not audit:
            continue
        validator = checker = reference = None
        try:
            validator = runner.prepare(judge_source(judges / task.id, "validator"))
            if found:
                checker = runner.prepare(judge_source(judges / task.id, "checker"))
                reference = runner.prepare(task.reference)
        except (ValueError, OSError) as error:
            result["judge_error"] = str(error)
        with TemporaryDirectory(prefix="contest-verification-") as work:
            cwd = Path(work)
            validation = {}
            if "input_audit" in item:
                result["input_audit"] = []
                for case in audit:
                    status = "judge_unavailable"
                    try:
                        raw = Path(case["input"]).read_bytes()
                        digest = hashlib.sha256(raw).hexdigest()
                        if digest != case["sha256"]:
                            status = "digest_mismatch"
                        elif validator:
                            if digest not in validation:
                                validation[digest] = validate(raw.decode("utf-8"), runner, cwd, validator)
                            status = validation[digest]
                    except (ValueError, OSError):
                        status = "execution_error"
                    audit_by_family[case["family"]][status] += 1
                    result["input_audit"].append({"sha256": case["sha256"], "family": case["family"],
                                                  "validator": status})
            for name, witness in found.items():
                validity, status = "judge_unavailable", "judge_unavailable"
                family = witness.get("family", "unknown")
                try:
                    if name not in task.targets:
                        raise ValueError(f"unknown program {name}")
                    raw_bytes = Path(witness["input"]).read_bytes()
                    raw = raw_bytes.decode("utf-8")
                    if validator:
                        digest = hashlib.sha256(raw_bytes).hexdigest()
                        validity = validation.get(digest) or validate(raw, runner, cwd, validator)
                        if validity != "accepted":
                            status = validity
                        elif checker and reference:
                            program = runner.prepare(task.targets[name])
                            status = compare_outputs(raw, runner, cwd, checker, reference, program)
                except (ValueError, OSError):
                    status = "execution_error"
                result["witnesses"][name] = status
                result["witness_details"][name] = {"family": family, "validator": validity, "outcome": status}
                by_family[family][status] += 1
    counts = Counter(status for result in results for status in result["witnesses"].values())
    macro = sum(sum(s in CONFIRMED for s in t["witnesses"].values()) / t["targets"]
                for t in results) / len(results) if results else 0.0
    confirmed = sum(counts[status] for status in CONFIRMED)
    false_positives = sum(counts[status] for status in FALSE_POSITIVE)
    audited = Counter()
    for values in audit_by_family.values():
        audited.update(values)
    witness_validation = Counter(entry["validator"] for result in results for entry in result["witness_details"].values())
    return {"source_report": str(report.resolve()), "counts": counts,
            "local_findings": counts.total(), "confirmed": confirmed, "false_positives": false_positives,
            "unchecked": counts.total() - confirmed - false_positives, "witness_validation": witness_validation,
            "by_family": by_family, "input_audit": {"counts": audited, "by_family": audit_by_family},
            "targets": sum(t["targets"] for t in results), "mean_per_task": macro, "tasks": results}


def validate(raw: str, runner: Runner, cwd: Path, validator: list[str]) -> str:
    checked_input = runner.run(validator, raw, cwd)
    if checked_input.status == "ok":
        return "accepted"
    return "invalid_input" if checked_input.status == "re" and checked_input.returncode in {1, 2, 3} else "validator_error"


def compare_outputs(raw: str, runner: Runner, cwd: Path, checker: list[str],
                    reference: list[str], program: list[str]) -> str:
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
    def outcome():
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

    status = outcome()
    return "unstable" if status in CONFIRMED and outcome() != status else status
