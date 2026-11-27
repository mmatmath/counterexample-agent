"""Local differential testing for a small, integer-output 0/1 knapsack task."""

import argparse
import re
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import combinations, permutations, product
from pathlib import Path
from time import perf_counter


MAX_ITEMS = 12
MAX_CAPACITY = 20
MAX_VALUE = 100
SMALL_ITEMS = ((1, 1), (1, 2), (2, 1), (2, 3))


@dataclass(frozen=True)
class Case:
    capacity: int
    items: tuple[tuple[int, int], ...]

    def as_input(self) -> str:
        lines = [f"{len(self.items)} {self.capacity}"]
        lines.extend(f"{weight} {value}" for weight, value in self.items)
        return "\n".join(lines) + "\n"

    def is_valid(self) -> bool:
        return (
            1 <= self.capacity <= MAX_CAPACITY
            and 1 <= len(self.items) <= MAX_ITEMS
            and all(
                1 <= weight <= MAX_CAPACITY and 1 <= value <= MAX_VALUE
                for weight, value in self.items
            )
        )


def boundary_cases() -> Iterator[Case]:
    for capacity, weight, value in product(
        (1, MAX_CAPACITY), (1, MAX_CAPACITY), (1, MAX_VALUE)
    ):
        yield Case(capacity, ((weight, value),))
    for capacity in (1, MAX_CAPACITY):
        yield Case(capacity, ((1, MAX_VALUE),) * MAX_ITEMS)


def order_cases() -> Iterator[Case]:
    for pair in combinations(SMALL_ITEMS, 2):
        capacity = max(weight for weight, _ in pair)
        for items in permutations(pair):
            yield Case(capacity, items)


def exhaustive_cases() -> Iterator[Case]:
    for size in range(1, 4):
        for items in product(SMALL_ITEMS, repeat=size):
            for capacity in range(1, 4):
                yield Case(capacity, items)


def best_value(case: Case) -> int:
    best = 0
    for size in range(1, len(case.items) + 1):
        for subset in combinations(case.items, size):
            if sum(weight for weight, _ in subset) <= case.capacity:
                best = max(best, sum(value for _, value in subset))
    return best


def check_solution(command: list[str], case: Case, timeout: float) -> tuple[str, str]:
    expected = best_value(case)
    try:
        result = subprocess.run(
            command, input=case.as_input().encode("ascii"), capture_output=True, timeout=timeout
        )
    except subprocess.TimeoutExpired:
        return "TIMEOUT", f"Exceeded the local timeout of {timeout:g}s."

    if result.returncode:
        stderr = result.stderr[:240].decode("utf-8", errors="replace")
        return "RUNTIME_ERROR", f"Exit code {result.returncode}. Stderr: {stderr!r}"

    output = result.stdout.strip()
    try:
        actual = int(output) if re.fullmatch(rb"[+-]?[0-9]+", output) else None
    except ValueError:
        actual = None
    if actual != expected:
        return "WRONG_ANSWER", f"Expected: {expected}. Stdout: {output[:240]!r}"
    return "OK", ""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("solution", type=Path, help="A trusted local Python script")
    parser.add_argument("--timeout", type=float, default=2.0, help="Seconds per input")
    parser.add_argument("--save-input", type=Path, help="Save the first failing input to a new file")
    args = parser.parse_args()
    if not args.solution.is_file():
        parser.error(f"Solution file not found: {args.solution}")
    if not 0 < args.timeout < float("inf"):
        parser.error("--timeout must be a positive finite number")

    command = [sys.executable, str(args.solution.resolve())]
    generators = (boundary_cases, order_cases, exhaustive_cases)
    seen: set[Case] = set()
    started = perf_counter()
    for generate in generators:
        for case in generate():
            if case in seen:
                continue
            if not case.is_valid():
                raise ValueError(f"{generate.__name__} produced an invalid case: {case}")
            seen.add(case)
            status, details = check_solution(command, case, args.timeout)
            if status == "OK":
                continue
            print(f"{status} in {generate.__name__}, test {len(seen)}")
            print(details)
            print("Input:")
            print(case.as_input(), end="")
            if args.save_input:
                try:
                    with args.save_input.open("x", encoding="ascii", newline="\n") as file:
                        file.write(case.as_input())
                except OSError as error:
                    print(f"Could not save input: {error}", file=sys.stderr)
            return 2 if status == "TIMEOUT" else 1

    print(f"OK: {len(seen)} unique tests in {perf_counter() - started:.2f}s.")
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["contest"]:
        from contest_baseline import main as contest_main

        sys.exit(contest_main(sys.argv[2:]))
    sys.exit(main())
