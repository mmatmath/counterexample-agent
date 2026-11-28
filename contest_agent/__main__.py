from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
import math
import os
import sys
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

from .agent import ROLE_GUIDANCE, VERDICT_ISSUES, Agent, Settings
from .model import Caps, Ledger, ModelError, Qwen, QwenFallback
from .pack import load_tasks
from .runner import Runner
from .strategy import FAMILIES
from .structures import infer_structure
from .timing import TimingProbes
from .verify import verify_witnesses


DEFAULT_ENDPOINT = "https://hack-contest.hse-hack-club.ru/v1"
DEFAULT_MODEL = "Qwen/Qwen3-Coder-Next"


def nonnegative(value: str) -> int:
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("expected nonnegative integer")
    return number


def positive(value: str) -> int:
    number = nonnegative(value)
    if number == 0:
        raise argparse.ArgumentTypeError("expected positive integer")
    return number


def duration(value: str) -> float:
    seconds = float(value)
    if not math.isfinite(seconds) or seconds <= 0:
        raise argparse.ArgumentTypeError("expected positive finite duration")
    return seconds


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(prog="python -m contest_agent")
    cli.add_argument("--state", type=Path, default=Path(".contest-agent"), help="state and quota ledger for one stage")
    actions = cli.add_subparsers(dest="action", required=True)
    run = actions.add_parser("run", help="find local counterexamples")
    run.add_argument("archive", type=Path)
    run.add_argument("--task", action="append", help="run only these IDs; may be repeated")
    run.add_argument("--mode", choices=("local", "one-shot", "iterative"), default="iterative")
    run.add_argument("--jobs", type=positive, default=2)
    run.add_argument("--model-jobs", type=positive, default=2)
    run.add_argument("--hypotheses", type=int, choices=range(1, len(ROLE_GUIDANCE) + 1), default=1,
                     help="number of specialized follow-up roles per task")
    run.add_argument("--serial-specialists", action="store_true",
                     help="run and evaluate each specialist before calling the next one for the task")
    run.add_argument("--feedback-rounds", type=nonnegative, default=1,
                     help="bounded rounds of model-written tests and local feedback")
    run.add_argument("--tool-rounds", type=nonnegative, default=0,
                     help="additional turns per specialist using detailed local execution feedback")
    run.add_argument("--timing-candidates", type=nonnegative, default=0,
                     help="shortlist this many passing slow inputs per open variant and remeasure serially")
    run.add_argument("--audit-inputs", action="store_true",
                     help="retain distinct locally admitted inputs for independent validation")
    run.add_argument("--repair-rounds", type=nonnegative, default=1,
                     help="maximum model repair requests per partially calibrated task")
    run.add_argument("--code-diff", action="store_true", help="include a compact source comparison in model follow-ups")
    run.add_argument("--cases", type=nonnegative, default=100, help="local candidate attempts per task")
    run.add_argument("--model-cases", type=nonnegative, default=12, help="generated attempts per follow-up")
    run.add_argument("--seed", type=int, default=1)
    run.add_argument("--timeout", type=duration, default=4, help="wall seconds per local process")
    run.add_argument("--wall", type=duration, default=600, help="search and profiling window in seconds")
    run.add_argument("--max-input-bytes", type=positive, default=15 * 1024 * 1024)
    run.add_argument("--cxx", default=os.environ.get("CXX") or "g++")
    run.add_argument("--cxx-include", action="append", default=[], help="force-include a C++ header; may be repeated")
    run.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    run.add_argument("--model", default=DEFAULT_MODEL)
    run.add_argument("--api-key-env", help="explicit environment variable for the primary provider key")
    run.add_argument("--fallback-endpoint", help="optional OpenAI-compatible endpoint for a second Qwen provider")
    run.add_argument("--fallback-model", default=DEFAULT_MODEL)
    run.add_argument("--fallback-key-env", default="QWEN_FALLBACK_API_KEY")
    run.add_argument("--fallback-hourly-input-limit", type=nonnegative)
    run.add_argument("--fallback-hourly-output-limit", type=nonnegative)
    run.add_argument("--fallback-stage-input-limit", type=nonnegative)
    run.add_argument("--fallback-stage-output-limit", type=nonnegative)
    run.add_argument("--tokenizer", type=Path, help="local Qwen tokenizer.json; needs optional tokenizers package")
    run.add_argument("--input-budget", type=nonnegative, default=25000)
    run.add_argument("--output-budget", type=nonnegative, default=24000)
    run.add_argument("--plan-tokens", type=positive, default=3600, help="maximum output tokens per planning request")
    run.add_argument("--search-tokens", type=positive, default=1400, help="maximum output tokens per follow-up")
    run.add_argument("--hourly-input-limit", type=nonnegative, default=100000)
    run.add_argument("--hourly-output-limit", type=nonnegative, default=500000)
    run.add_argument("--stage-input-limit", type=nonnegative, default=2000000)
    run.add_argument("--stage-output-limit", type=nonnegative, default=1000000)
    run.add_argument("--refresh-plans", action="store_true", help="calibrate new plans for this run")
    run.add_argument("--search-plans", type=Path, help="optional directory of search-only JSON plans named TASK.json")
    run.add_argument("--ablate", action="append", choices=FAMILIES, default=[],
                     help="locally compare the full schedule against removing this family")
    run.add_argument("--shrink-probes", type=nonnegative, default=0,
                     help="locally probe smaller versions of each reproduced witness")
    run.add_argument("--zip", type=Path, help="write one witness per locally failed solution")
    verify = actions.add_parser("verify", help="score witnesses with separate validators and checkers")
    verify.add_argument("archive", type=Path)
    verify.add_argument("report", type=Path)
    verify.add_argument("judges", type=Path)
    verify.add_argument("--cxx", default=os.environ.get("CXX") or "g++")
    verify.add_argument("--cxx-include", action="append", default=[])
    verify.add_argument("--timeout", type=duration, default=4)
    actions.add_parser("usage", help="show reported usage and unreported reservations")
    return cli


def write_zip(path: Path, results: list[dict]) -> int:
    found = [(f"{key}.in", Path(value["input"])) for result in results
             for key, value in sorted(result["findings"].items())]
    total = sum(file.stat().st_size for _, file in found)
    if len(found) > 128 or total > 20 * 1024 * 1024:
        raise ValueError("witnesses exceed the contest limits for one ZIP")
    path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".zip", delete=False) as output:
        temporary = Path(output.name)
    try:
        with ZipFile(temporary, "w", compression=ZIP_DEFLATED) as archive:
            for name, file in found:
                archive.write(file, arcname=name)
        if temporary.stat().st_size > 15 * 1024 * 1024:
            raise ValueError("compressed witness archive exceeds 15 MiB")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return len(found)


def summarize(results: list[dict]) -> dict:
    families = defaultdict(Counter)
    properties = defaultdict(Counter)
    for task in results:
        for family, counts in task["families"].items():
            families[family].update(counts)
        for name, counts in task.get("properties", {}).items():
            properties[name].update(counts)
    return {
        "found": sum(len(task["findings"]) for task in results),
        "targets": sum(task["targets"] for task in results),
        "mean_per_task": sum(len(task["findings"]) / task["targets"] for task in results) / len(results),
        "prepared_tasks": sum(task["plan_hash"] is not None for task in results),
        "families": families,
        "properties": properties,
        "timing_candidates": sum(len(task.get("timing_or_output_candidates", {})) for task in results),
        "profiled_candidates": sum(len(task.get("profiling", {}).get("candidates", {})) for task in results),
        "profiled_timeouts": sum(len(task.get("profiling", {}).get("timeouts", {})) for task in results),
    }


def compare(full: list[dict], reduced: list[dict], family: str) -> dict:
    original = {name for task in full for name in task["findings"]}
    alternative = {name for task in reduced for name in task["findings"]}
    return {
        "omitted": family, **summarize(reduced),
        "difference": len(original) - len(alternative),
        "only_full": sorted(original - alternative),
        "only_without_family": sorted(alternative - original),
        "tasks": reduced,
    }


def search_arm(pool, agent, tasks, plans, deadline, timing_limit):
    agent.runner.deadline = agent.settings.deadline
    if not timing_limit:
        return list(pool.map(agent.search, tasks, plans))
    with tempfile.TemporaryDirectory(prefix="contest-profile-") as work:
        probes = [TimingProbes(timing_limit, Path(work) / task.id) for task in tasks]
        results = list(pool.map(agent.search, tasks, plans, probes))
        # All search futures have finished. Profile one reference/target pair at a time.
        agent.runner.deadline = deadline
        for task, plan, timing, result in zip(tasks, plans, probes, results):
            if plan.plan and not VERDICT_ISSUES.intersection(plan.issues) and result.get("remaining"):
                evidence = agent.directory / "inputs" / agent.evidence_tag / task.id
                result["profiling"] = timing.confirm(
                    agent.runner, plan.plan, result["remaining"], deadline, evidence,
                    declared_cpu_limit=result.get("declared_cpu_limit_seconds"),
                    structure=infer_structure(task.statement, task.samples))
        return results


def main() -> int:
    cli = parser()
    args = cli.parse_args()
    directory = args.state.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    run_id = uuid.uuid4().hex
    if args.action == "usage":
        ledger = Ledger(directory / "tokens.sqlite3", run_id, Caps(0, 0, 0, 0))
        print(json.dumps(ledger.report(all_runs=True), ensure_ascii=False, indent=2))
        return 0

    try:
        tasks = load_tasks(args.archive)
        if args.action == "verify":
            runner = Runner(directory / "build", args.cxx, args.timeout, tuple(args.cxx_include))
            verification = verify_witnesses(tasks, args.report, args.judges, runner)
            encoded = json.dumps(verification, ensure_ascii=False, indent=2)
            reports = directory / "runs"
            reports.mkdir(exist_ok=True)
            Runner.write_atomic(reports / f"verification-{run_id}.json", encoded)
            print(encoded)
            return 0
        if args.task:
            missing = set(args.task) - {task.id for task in tasks}
            if missing:
                raise ValueError("unknown tasks: " + ", ".join(sorted(missing)))
            tasks = [task for task in tasks if task.id in args.task]
        if args.search_plans and not args.search_plans.is_dir():
            raise ValueError("--search-plans must point to a directory")
        token = (os.environ.get(args.api_key_env, "") if args.api_key_env else
                 os.environ.get("HACK_TOKEN") or os.environ.get("TEAM_API_KEY") or "")
        if args.ablate:
            if args.refresh_plans:
                raise ValueError("ablation requires frozen cached plans; omit --refresh-plans")
            args.mode = "local"
        if args.input_budget == 0 or args.output_budget == 0:
            args.mode = "local"
        if args.mode != "local" and not token and not args.fallback_endpoint:
            key = args.api_key_env or "HACK_TOKEN or TEAM_API_KEY"
            raise ValueError(f"set {key} or use --mode local")
        caps = Caps(args.input_budget, args.output_budget, args.hourly_input_limit,
                    args.hourly_output_limit, args.stage_input_limit, args.stage_output_limit)
        ledger = Ledger(directory / "tokens.sqlite3", run_id, caps)
        started = time.monotonic()
        timing_reserve = min(args.wall * 0.2, 60) if args.timing_candidates else 0
        deadline = started + args.wall
        search_deadline = deadline - timing_reserve
        model = Qwen(args.endpoint, args.model, token, ledger, min(60, args.wall),
                     args.tokenizer, args.model_jobs, deadline=search_deadline)
        if args.fallback_endpoint and args.mode != "local":
            fallback_token = os.environ.get(args.fallback_key_env, "")
            if not fallback_token:
                raise ValueError(f"set {args.fallback_key_env} to enable the fallback provider")
            quota = {name: value for name in ("hourly_input", "hourly_output", "stage_input", "stage_output")
                     if (value := getattr(args, f"fallback_{name}_limit")) is not None}
            fallback = Qwen(args.fallback_endpoint, args.fallback_model, fallback_token, ledger, min(60, args.wall),
                            args.tokenizer, args.model_jobs, provider="fallback", caps=replace(caps, **quota),
                            deadline=search_deadline)
            model = QwenFallback(model, fallback)
        runner = Runner(directory / "build", args.cxx, args.timeout, tuple(args.cxx_include))
        settings = Settings(args.cases, args.model_cases, args.max_input_bytes, args.seed, args.mode,
                            args.hypotheses, search_deadline, args.plan_tokens,
                            args.search_tokens, args.refresh_plans, shrink_probes=args.shrink_probes,
                            feedback_rounds=args.feedback_rounds, code_diff=args.code_diff,
                            serial_specialists=args.serial_specialists, tool_rounds=args.tool_rounds,
                            audit_inputs=args.audit_inputs, search_plans=args.search_plans)
        agent = Agent(directory, runner, settings, model, run_id + "/full")
        comparisons = []
        with ThreadPoolExecutor(max_workers=args.jobs) as pool:
            plans = list(pool.map(agent.prepare, tasks))
            if args.mode == "iterative":
                for _ in range(args.repair_rounds):
                    if not any(plan.retryable for plan in plans):
                        break
                    plans = list(pool.map(agent.prepare, tasks, plans))
            if args.ablate:
                deadline = time.monotonic() + args.wall
                agent.settings = replace(settings, deadline=deadline - timing_reserve)
            results = search_arm(pool, agent, tasks, plans, deadline, args.timing_candidates)
            for family in dict.fromkeys(args.ablate):
                deadline = time.monotonic() + args.wall
                arm = replace(settings, deadline=deadline - timing_reserve, omitted=frozenset({family}))
                reduced = Agent(directory, runner, arm, model, run_id + f"/without-{family}")
                comparisons.append(compare(results, search_arm(pool, reduced, tasks, plans, deadline,
                                                               args.timing_candidates), family))
        report = {
            "run_id": run_id, "mode": args.mode, "seed": args.seed,
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "cases_per_task": args.cases, "wall_seconds": args.wall, "process_timeout": args.timeout,
            "shrink_probes_per_witness": args.shrink_probes,
            "feedback_rounds": args.feedback_rounds, "repair_rounds": args.repair_rounds, "code_diff": args.code_diff,
            "hypotheses": args.hypotheses, "jobs": args.jobs,
            "model_jobs": args.model_jobs, "tool_rounds": args.tool_rounds,
            "serial_specialists": args.serial_specialists,
            "model_cases_per_turn": args.model_cases, "token_caps": vars(caps),
            "plan_tokens": args.plan_tokens, "search_tokens": args.search_tokens,
            "timing_shortlist_per_target": args.timing_candidates, "timing_reserved_seconds": timing_reserve,
            "audit_inputs": args.audit_inputs,
            **summarize(results), "tasks": results, "usage": ledger.report(),
        }
        if comparisons:
            report["ablation"] = comparisons
        if args.zip:
            report["zip"] = {"path": str(args.zip.resolve()), "files": write_zip(args.zip, results)}
        encoded = json.dumps(report, ensure_ascii=False, indent=2)
        reports = directory / "runs"
        reports.mkdir(exist_ok=True)
        Runner.write_atomic(reports / f"{run_id}.json", encoded)
        print(encoded)
        return 0
    except (ValueError, OSError, ImportError, BadZipFile, ModelError) as error:
        cli.exit(2, str(error) + "\n")


if __name__ == "__main__":
    sys.exit(main())
