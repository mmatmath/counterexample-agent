"""Generate and verify tests without using task IDs to choose skills."""

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from itertools import chain, islice
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from planner import Planner
from skills import layout, mutate


MEMBER = re.compile(r"([1-9][0-9]*)/(statement\.md|input\.json|\1-(?:correct|checker|validator|[1-9][0-9]*)\.(?:py|cpp))")
SAMPLE = re.compile(
    r"(?:\*\*|^#{1,6}\s+)(?:Ввод|Input)(?:\*\*)?\s*```[^\n]*\n(.*?)```"
    r"\s*(?:\*\*|^#{1,6}\s+)(?:Вывод|Output)(?:\*\*)?\s*```[^\n]*\n(.*?)```",
    re.IGNORECASE | re.DOTALL | re.MULTILINE,
)
PROGRAM_ERRORS = (OSError, ValueError, subprocess.TimeoutExpired)


def env_for_program():
    secrets = {"HACK_TOKEN", "HACK_TOKEN_FILE", "QWEN_API_KEY"}
    return {key: value for key, value in os.environ.items() if key.upper() not in secrets}


def compile_program(source, build, compiler):
    if source.suffix == ".py":
        return [sys.executable, str(source.resolve())]
    binary = build / (source.stem + (".exe" if os.name == "nt" else ""))
    result = subprocess.run(
        [compiler, "-std=gnu++17", "-O2", "-include", "cstdint", str(source.resolve()), "-o", str(binary)],
        capture_output=True, timeout=60, env=env_for_program(),
    )
    if result.returncode:
        raise ValueError(result.stderr.decode(errors="replace")[:500].strip())
    return [str(binary)]


def run(command, timeout, data=None, files=()):
    try:
        return subprocess.run([*command, *files], input=data, capture_output=True,
                              timeout=timeout, env=env_for_program())
    except subprocess.TimeoutExpired:
        return None


def source_file(folder, stem):
    return next((file for file in (folder / (stem + ".py"), folder / (stem + ".cpp")) if file.is_file()), None)


def samples_from(statement):
    return [((data.strip() + "\n").encode(), (answer.strip() + "\n").encode())
            for data, answer in SAMPLE.findall(statement)]


def compatible(plan, data):
    try:
        layout.validate(plan, data)
    except (ValueError, StopIteration):
        return False
    return True


def prepare(statement, samples, planner, schema, validator):
    try:
        plan, origin = planner.plan(statement, schema)
        if any(not compatible(plan, data) for data, _ in samples):
            raise ValueError("Schema rejected a statement sample")
        if origin in ("qwen", "cache") and not (samples or validator):
            raise ValueError("No sample or external validator to check the inferred schema")
        return plan, origin
    except ValueError:
        if validator and samples:
            return None, "validated_mutations"
        raise


def generated(plan, samples, validator, args, *, seed):
    rng = Random(seed)
    sources = []
    if plan:
        sources.append(layout.generate(plan, rng, args.max_cases * 8))
    if validator:
        sources.append(mutate.generate([data for data, _ in samples], rng))
    seen = {tuple(data.split()) for data, _ in samples}
    for data in chain.from_iterable(sources):
        key = tuple(data.split())
        if not key or key in seen:
            continue
        seen.add(key)
        if validator:
            result = run(validator, args.timeout, data)
            if result is None or result.returncode:
                continue
        yield data


def normalize(output, answer):
    if answer == "integer":
        token = output.strip()
        if not re.fullmatch(rb"[+-]?[0-9]{1,4096}", token):
            raise ValueError("Expected an integer output")
        return int(token)
    return output.split()


def compare(answer, checker, build, timeout, data, output, expected):
    if answer == "checker":
        paths = [build / name for name in ("test.in", "actual.out", "reference.out")]
        for path, value in zip(paths, (data, output, expected)):
            path.write_bytes(value)
        result = run(checker, timeout, files=[str(path) for path in paths])
        if result is None or result.returncode not in (0, 1, 2):
            return "checker_error"
        return "ok" if not result.returncode else "wrong_answer"
    try:
        return "ok" if normalize(output, answer) == normalize(expected, answer) else "wrong_answer"
    except ValueError:
        return "wrong_answer"


def verdict(command, timeout, data, verify):
    result = run(command, timeout, data)
    if result is None:
        return "timeout"
    if result.returncode:
        return "runtime_error"
    return verify(result.stdout)


def test_problem(folder, build, args, planner):
    problem = folder.name
    text = (folder / "statement.md").read_text(encoding="utf-8-sig")
    samples = samples_from(text)
    validator_file = source_file(folder, f"{problem}-validator")
    checker_file = source_file(folder, f"{problem}-checker")
    validator = compile_program(validator_file, build, args.compiler) if validator_file else None
    checker = compile_program(checker_file, build, args.compiler) if checker_file else None
    plan, origin = prepare(text, samples, planner, folder / "input.json", validator)
    answer = "checker" if checker else plan["answer"] if plan else "checker"
    if answer == "checker" and not checker:
        raise ValueError("A custom output checker is required for this task")
    reference_file = source_file(folder, f"{problem}-correct")
    if reference_file is None:
        raise ValueError("Missing reference solution")
    reference = compile_program(reference_file, build, args.compiler)
    for data, expected in samples:
        if validator and verdict(validator, args.timeout, data, lambda _: "ok") != "ok":
            raise ValueError("Input validator rejected a statement sample")
        reference_result = run(reference, args.timeout, data)
        if (reference_result is None or reference_result.returncode
                or compare(answer, checker, build, args.timeout, data, reference_result.stdout, expected) != "ok"):
            raise ValueError("Reference disagrees with a statement sample")

    targets = {}
    compile_errors = {}
    for source in sorted(folder.iterdir()):
        name = source.stem
        if source.suffix not in (".py", ".cpp") or not re.fullmatch(rf"{problem}-[1-9][0-9]*", name):
            continue
        try:
            targets[name] = compile_program(source, build, args.compiler)
        except PROGRAM_ERRORS as error:
            compile_errors[name] = str(error)

    found = {}
    kinds = {}
    tested = oracle_errors = 0
    pending = targets.copy()
    timeouts = dict.fromkeys(targets, 0)
    for data in islice(generated(plan, samples, validator, args, seed=args.seed), args.max_cases):
        if not pending:
            break
        expected = run(reference, args.timeout, data)
        if (expected is None or expected.returncode
                or compare(answer, checker, build, args.timeout, data, expected.stdout, expected.stdout) != "ok"):
            oracle_errors += 1
            continue
        tested += 1

        def verify(output):
            return compare(answer, checker, build, args.timeout, data, output, expected.stdout)

        for name, command in list(pending.items()):
            result = verdict(command, args.timeout, data, verify)
            if result == "timeout":
                timeouts[name] += 1
                if timeouts[name] == 2:
                    del pending[name]
            if result in ("wrong_answer", "runtime_error") and verdict(command, args.timeout, data, verify) == result:
                found[name + ".in"] = data
                kinds[name] = result
                del pending[name]
    return {
        "schema_source": origin, "schema": plan, "tested_inputs": tested, "oracle_errors": oracle_errors,
        "confirmed": kinds, "unresolved": [name for name in targets if name not in kinds],
        "compile_errors": compile_errors, "timeouts": {name: n for name, n in timeouts.items() if n},
    }, found


def unpack(source, temporary):
    if source.is_dir():
        return source.resolve()
    with ZipFile(source) as archive:
        for name in archive.namelist():
            if MEMBER.fullmatch(name):
                archive.extract(name, temporary)
    return temporary


def run_contest(args, output, temporary, planner):
    folder = unpack(args.source, temporary / "sources")
    problems = sorted(
        (path for path in folder.iterdir() if path.is_dir() and re.fullmatch(r"[1-9][0-9]*", path.name)),
        key=lambda path: int(path.name),
    )
    if args.problem:
        problems = [path for path in problems if path.name == str(args.problem)]
    if not problems:
        raise ValueError("No matching task directory")
    report = {}
    tests = {}
    for path in problems:
        try:
            report[path.name], new_tests = test_problem(path, temporary, args, planner)
            tests.update(new_tests)
            print(f"{path.name}: {len(new_tests)} local candidates", flush=True)
        except PROGRAM_ERRORS as error:
            report[path.name] = {"status": "skipped", "reason": str(error)}
            print(f"{path.name}: skipped ({error})", flush=True)
    output.mkdir(parents=True)
    if tests:
        with ZipFile(output / "submission.zip", "w", compression=ZIP_DEFLATED) as archive:
            for name, data in tests.items():
                archive.writestr(name, data)
    return {"problems": report, "candidates": len(tests)}


def run_generate(args, output, temporary, planner):
    statement = args.source.read_text(encoding="utf-8-sig")
    samples = samples_from(statement)
    validator = compile_program(args.validator, temporary, args.compiler) if args.validator else None
    plan, origin = prepare(statement, samples, planner, args.schema, validator)
    cases = list(islice(generated(plan, samples, validator, args, seed=args.seed), args.max_cases))
    output.mkdir(parents=True)
    for index, data in enumerate(cases, 1):
        (output / f"{index:03}.in").write_bytes(data)
    return {"generated": len(cases), "schema_source": origin, "schema": plan}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    for mode in ("contest", "generate"):
        command = modes.add_parser(mode)
        command.add_argument("source", type=Path)
        command.add_argument("--output", type=Path)
        command.add_argument("--max-cases", type=int, default=48)
        command.add_argument("--seed", type=int, default=17)
        command.add_argument("--timeout", type=float, default=2)
        command.add_argument("--compiler", default="g++")
        command.add_argument("--qwen-url", help="Explicitly enable planning through this chat/completions endpoint")
        command.add_argument("--qwen-requests", type=int, default=10)
        command.add_argument("--plan-cache", type=Path, default=Path(".agent-plans"))
        if mode == "contest":
            command.add_argument("--problem", type=int)
        else:
            command.add_argument("--schema", type=Path)
            command.add_argument("--validator", type=Path)
    args = parser.parse_args(argv)
    if args.max_cases < 1 or args.qwen_requests < 0 or not 0 < args.timeout < float("inf"):
        parser.error("Invalid generation, request, or timeout limit")
    output = args.output or Path(f"{args.mode}-{datetime.now():%Y%m%d-%H%M%S}")
    if output.exists():
        parser.error(f"Choose a new output directory: {output}")
    planner = None
    try:
        planner = Planner(args.qwen_url, args.plan_cache, args.qwen_requests)
        operation = run_contest if args.mode == "contest" else run_generate
        with TemporaryDirectory(prefix="test-agent-") as folder:
            report = operation(args, output, Path(folder), planner)
        report.update(seed=args.seed, max_cases=args.max_cases, model_requests=planner.usage)
        (output / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    except (*PROGRAM_ERRORS, BadZipFile) as error:
        if planner and planner.usage:
            print(json.dumps({"model_requests": planner.usage}), file=sys.stderr)
        parser.exit(2, f"{error}\n")
    print(f"Results: {output.resolve()}")
    return 0
