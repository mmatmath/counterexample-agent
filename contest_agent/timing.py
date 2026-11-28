from __future__ import annotations

import time
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from pathlib import Path
from statistics import median

from .runner import Run, Runner
from .strategy import Plan, PlanError


MIN_SECONDS = 0.020
MIN_GAP = 0.010
MIN_RATIO = 1.5
REPEATS = 3


@dataclass(frozen=True)
class Probe:
    digest: bytes
    family: str
    reference: Run
    target: Run


class TimingProbes:
    def __init__(self, limit: int, work: Path):
        self.limit, self.work = limit, work
        self.work.mkdir()
        self.entries: dict[str, list[Probe]] = defaultdict(list)
        self.references = Counter()
        self.commands: dict[str, list[str]] = {}
        self.reference: list[str] | None = None

    def path(self, digest: bytes) -> Path:
        return self.work / f"{digest.hex()}.in"

    def observe(self, name: str, digest: bytes, raw: str, family: str, reference: Run, target: Run,
                reference_command: list[str], target_command: list[str]) -> None:
        cpu = reference.cpu_seconds is not None and target.cpu_seconds is not None
        gold, observed = seconds(reference, cpu), seconds(target, cpu)
        if target.status != "timeout" and observed < max(MIN_SECONDS, MIN_RATIO * gold, gold + MIN_GAP):
            return
        entry = Probe(digest, family, replace(reference, stdout=""), replace(target, stdout=""))
        entries = self.entries[name]
        entries.append(entry)
        cpu = all(probe.reference.cpu_seconds is not None and probe.target.cpu_seconds is not None
                  for probe in entries)
        entries.sort(key=lambda p: (p.target.status == "timeout", seconds(p.target, cpu),
                                    seconds(p.target, cpu) - seconds(p.reference, cpu), p.digest), reverse=True)
        removed = entries.pop() if len(entries) > self.limit else None
        if removed is entry:
            return
        if not self.references[digest]:
            Runner.write_atomic(self.path(digest), raw)
        self.references[digest] += 1
        self.commands[name], self.reference = target_command, reference_command
        if removed:
            self.references[removed.digest] -= 1
            if not self.references[removed.digest]:
                self.path(removed.digest).unlink()
                del self.references[removed.digest]

    def confirm(self, runner: Runner, plan: Plan, names: list[str], deadline: float, evidence: Path,
                *, declared_cpu_limit: float | None = None, structure=None) -> dict:
        profiled, screening, timed_out = {}, {}, {}
        for name in names:
            entries = self.entries.get(name)
            if not entries:
                continue
            outcomes = Counter(shortlisted=len(entries))
            screening[name] = outcomes
            candidates = []
            timeouts = []
            for entry in entries:
                if time.monotonic() >= deadline:
                    outcomes["wall_budget"] += 1
                    continue
                raw = self.path(entry.digest).read_text(encoding="utf-8")
                try:
                    if not plan.valid(raw, plan.max_bytes) or (structure and structure.rejection(raw)):
                        outcomes["validation_rejected"] += 1
                        continue
                    raised_timeout = 2 * max(runner.timeout, declared_cpu_limit or 0) if entry.target.status == "timeout" else None
                    pairs = self.measure(runner, plan, name, raw, deadline, raised_timeout)
                except (PlanError, OSError, ValueError):
                    outcomes["execution_or_check_error"] += 1
                    continue
                if not pairs:
                    outcomes["incomplete_or_disagreement"] += 1
                    continue
                if max(gold.elapsed for gold, _ in pairs) > runner.timeout / 2:
                    outcomes["insufficient_reference_headroom"] += 1
                    continue
                if any(target.status == "timeout" for _, target in pairs):
                    if not all(target.status == "timeout" for _, target in pairs):
                        outcomes["incomplete_or_disagreement"] += 1
                        continue
                    cpu = all(run.cpu_seconds is not None for pair in pairs for run in pair)
                    details = self.details(runner, entry, pairs, cpu, declared_cpu_limit)
                    details["target_wall_timeout_seconds"] = raised_timeout
                    timeouts.append((details["reference_wall_headroom_seconds"], entry.digest, details))
                    continue
                candidates.append((entry, pairs))
            cpu = all(run.cpu_seconds is not None for _, pairs in candidates for pair in pairs for run in pair)
            ranked = []
            for entry, pairs in candidates:
                details = self.details(runner, entry, pairs, cpu, declared_cpu_limit)
                ref, target = details["reference_seconds"], details["target_seconds"]
                gaps = [a - r for a, r in zip(target, ref)]
                if min(target) < MIN_SECONDS or min(gaps) < MIN_GAP or median(target) < MIN_RATIO * median(ref):
                    outcomes["unstable_slowdown"] += 1
                    continue
                ranked.append((median(target), median(gaps), entry.digest, details))
            outcomes["reproducible"] = len(ranked)
            if timeouts:
                outcomes["reproduced_timeout"] = len(timeouts)
                _, digest, details = max(timeouts, key=lambda item: item[:2])
                timed_out[name] = self.save(evidence, "profiled-timeouts", name, digest, details)
            if ranked:
                _, _, digest, details = max(ranked, key=lambda item: item[:3])
                profiled[name] = self.save(evidence, "profiled", name, digest, details)
        return {"candidates": profiled, "timeouts": timed_out, "screening": screening}

    def save(self, evidence: Path, folder: str, name: str, digest: bytes, details: dict) -> dict:
        path = evidence / folder / f"{name}.in"
        path.parent.mkdir(exist_ok=True)
        Runner.write_atomic(path, self.path(digest).read_text(encoding="utf-8"))
        return {**details, "input": str(path)}

    @staticmethod
    def details(runner: Runner, entry: Probe, pairs: list, cpu: bool, declared_cpu_limit: float | None) -> dict:
        ref, target = zip(*[(seconds(gold, cpu), seconds(observed, cpu)) for gold, observed in pairs])
        gold_wall = [gold.elapsed for gold, _ in pairs]
        details = {
            "family": entry.family, "sha256": entry.digest.hex(), "metric": "cpu" if cpu else "wall",
            "reference_seconds": ref, "target_seconds": target, "target_median_seconds": median(target),
            "median_gap_seconds": median(a - r for a, r in zip(target, ref)), "reference_wall_seconds": gold_wall,
            "reference_wall_headroom_seconds": runner.timeout - max(gold_wall),
            "reference_wall_fraction_of_timeout": max(gold_wall) / runner.timeout,
        }
        if declared_cpu_limit is not None:
            details["declared_cpu_limit_seconds"] = declared_cpu_limit
            if cpu:
                details["reference_max_fraction_of_cpu_limit"] = max(ref) / declared_cpu_limit
                details["target_median_fraction_of_cpu_limit"] = median(target) / declared_cpu_limit
        return details

    def measure(self, runner: Runner, plan: Plan, name: str, raw: str, deadline: float,
                raised_timeout: float | None = None) -> list:
        pairs = []
        for attempt in range(REPEATS):
            commands = [(self.reference, True), (self.commands[name], False)]
            if attempt % 2:
                commands.reverse()
            runs = []
            for command, is_reference in commands:
                if time.monotonic() >= deadline:
                    return []
                if not is_reference and raised_timeout is not None:
                    run = runner.run(command, raw, self.work, timeout=raised_timeout)
                else:
                    run = runner.run(command, raw, self.work)
                if run.status != "ok" and (is_reference or not raised_timeout or run.status != "timeout"):
                    return []
                runs.append(run)
            gold, target = reversed(runs) if attempt % 2 else runs
            if not plan.check(raw, gold.stdout, gold.stdout):
                return []
            if target.status == "ok" and not plan.check(raw, target.stdout, gold.stdout):
                return []
            pairs.append((gold, target))
        return pairs


def seconds(run: Run, cpu: bool) -> float:
    return run.cpu_seconds if cpu and run.cpu_seconds is not None else run.elapsed
