"""Run the offline baseline on the official ten-task contest archive."""

import argparse
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from itertools import islice
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from contest_cases import GENERATORS
from contest_checkers import reference_answer, wrong_answer


TASK_MEMBER = re.compile(r"(?:[1-9]|10)/(?:statement\.md|(?:[1-9]|10)-(?:correct|[1-5])\.(?:cpp|py))")
SAMPLE = re.compile(r"\*\*Ввод\*\*\s*```\s*([^\x60]+?)```\s*\*\*Вывод\*\*\s*```\s*([^\x60]+?)```")
ENV = {name: value for name, value in os.environ.items() if name.upper() not in {"HACK_TOKEN", "HACK_TOKEN_FILE"}}
# Some archive sources use fixed-width types through transitive includes.
CPP_FLAGS = ["-std=gnu++17", "-O2", "-include", "cstdint"]


def unpack(source: Path, folder: Path) -> Path:
    if source.is_dir():
        return source.resolve()
    with ZipFile(source) as archive:
        for name in archive.namelist():
            if TASK_MEMBER.fullmatch(name):
                archive.extract(name, folder)
    return folder


def program(source: Path, build: Path, compiler: str) -> list[str]:
    if source.suffix == ".py":
        return [sys.executable, str(source)]
    binary = build / (source.stem + (".exe" if os.name == "nt" else ""))
    result = subprocess.run(
        [compiler, *CPP_FLAGS, str(source), "-o", str(binary)],
        capture_output=True,
        timeout=60,
        env=ENV,
    )
    if result.returncode:
        error = result.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(error[:400])
    return [str(binary)]


def run(command: list[str], data: bytes, timeout: float) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(command, input=data, capture_output=True, timeout=timeout, env=ENV)
    except subprocess.TimeoutExpired:
        return None


def run_reference(problem, command, data, timeout):
    result = run(command, data, timeout)
    if result is None or result.returncode:
        return None
    return reference_answer(problem, data, result.stdout)


def verdict(problem, data, result, expected):
    if result is None:
        return "timeout"
    if result.returncode:
        return "runtime_error"
    return "wrong_answer" if wrong_answer(problem, data, result.stdout, expected) else "ok"


def find_tests(problem, folder, build, args):
    source = folder / str(problem)
    ref = next(iter(sorted(source.glob(f"{problem}-correct.*"))), None)
    statement = source / "statement.md"
    if ref is None or not statement.is_file():
        return {"error": "Missing statement or reference"}, {}

    with ThreadPoolExecutor(max_workers=4) as pool:
        commands = {
            f"{problem}-{index}": pool.submit(program, path, build, args.compiler)
            for index in range(1, 6)
            for path in sorted(source.glob(f"{problem}-{index}.*"))
            if path.suffix in {".py", ".cpp"}
        }
        ref_command = pool.submit(program, ref, build, args.compiler)
    try:
        reference = ref_command.result()
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        return {"error": f"Reference build failed: {error}"}, {}

    open_solutions = {}
    compile_errors = {}
    for index in range(1, 6):
        name = f"{problem}-{index}"
        if name not in commands:
            compile_errors[name] = "Source file missing"
            continue
        try:
            open_solutions[name] = commands[name].result()
        except (OSError, ValueError, subprocess.TimeoutExpired) as error:
            compile_errors[name] = str(error)

    sample_errors = 0
    samples = SAMPLE.findall(statement.read_text(encoding="utf-8-sig"))
    for sample, answer in samples:
        data = (sample.strip() + "\n").encode()
        expected = run_reference(problem, reference, data, args.timeout)
        if expected is None or expected != reference_answer(problem, data, answer.encode()):
            sample_errors += 1

    candidates = (text.encode("ascii") for text in GENERATORS[problem](Random(args.seed + problem)))
    # Limit source draws as well as unique tests, in case a generator emits many duplicates.
    unique_inputs = dict.fromkeys(islice(candidates, args.max_cases * 3))
    found, kinds = {}, {}
    tested = oracle_errors = 0
    timeouts = dict.fromkeys(open_solutions, 0)
    for data in islice(unique_inputs, args.max_cases):
        if not open_solutions:
            break
        expected = run_reference(problem, reference, data, args.timeout)
        if expected is None:
            oracle_errors += 1
            continue

        tested += 1
        for name, command in list(open_solutions.items()):
            result = run(command, data, args.timeout)
            status = verdict(problem, data, result, expected)
            if status == "timeout":
                timeouts[name] += 1
                if timeouts[name] == 2:
                    del open_solutions[name]
                continue
            if status != "ok" and verdict(problem, data, run(command, data, args.timeout), expected) == status:
                found[name + ".in"] = data
                kinds[name] = status
                del open_solutions[name]

    return {
        "tested_inputs": tested,
        "sample_errors": sample_errors,
        "oracle_errors": oracle_errors,
        "found": kinds,
        "unresolved": [name for name in timeouts if name not in kinds],
        "compile_errors": compile_errors,
        "timeouts": {name: count for name, count in timeouts.items() if count},
    }, found


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="problems.zip or the extracted directory")
    parser.add_argument("--output", type=Path, help="New directory for the report and upload ZIP")
    parser.add_argument("--problem", type=int, choices=GENERATORS, help="Run only one task")
    parser.add_argument("--max-cases", type=int, default=48, help="Maximum unique inputs per task")
    parser.add_argument("--seed", type=int, default=17)
    parser.add_argument("--timeout", type=float, default=2, help="Local seconds per program execution")
    parser.add_argument("--compiler", default="g++", help="Path to a C++17 compiler")
    args = parser.parse_args(argv)
    if args.max_cases < 1 or not 0 < args.timeout < float("inf"):
        parser.error("--max-cases and --timeout must be positive and finite")

    output = args.output or Path(f"contest-run-{datetime.now():%Y%m%d-%H%M%S}")
    if output.exists():
        parser.error(f"Choose a new output directory: {output}")
    report = {"seed": args.seed, "max_cases": args.max_cases, "timeout": args.timeout, "problems": {}}
    tests = {}
    try:
        with TemporaryDirectory(prefix="contest-baseline-") as temporary:
            build = Path(temporary)
            folder = unpack(args.source, build)
            for problem in ([args.problem] if args.problem else GENERATORS):
                result, found = find_tests(problem, folder, build, args)
                report["problems"][problem] = result
                tests.update(found)
                print(f"{problem}: {len(found)}/5 candidates", flush=True)
        output.mkdir(parents=True)
        report["candidates"] = len(tests)
        (output / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        if tests:
            with ZipFile(output / "submission.zip", "w", compression=ZIP_DEFLATED) as archive:
                for name, data in tests.items():
                    archive.writestr(name, data)
    except (OSError, ValueError) as error:
        parser.exit(2, f"{error}\n")

    print(f"{len(tests)} local candidates. Results: {output.resolve()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
