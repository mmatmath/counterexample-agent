"""Typed runtime environment settings for the contest harness."""
import os
from dataclasses import dataclass, field
from functools import partial
from typing import NamedTuple

from .role_names import DEFAULT_ROLES, math_profile


def _flag(value):
    values = {"1": True, "true": True, "yes": True, "on": True,
              "0": False, "false": False, "no": False, "off": False}
    try:
        return values[value.strip().lower()]
    except KeyError as exc:
        raise ValueError(f"expected a boolean flag, got {value!r}") from exc


class Setting(NamedTuple):
    default: object
    parse: object
    description: str


SETTINGS = {
    "HB_API_BASE": Setting("https://hack-contest.hse-hack-club.ru", str, "Model API base URL."),
    "HB_KEY": Setting("", str, "Team API credential."),
    "HB_MODEL": Setting("Qwen/Qwen3-Coder-Next", str, "Model identifier."),
    "HB_MAX_TOKENS": Setting(16000, int, "Maximum completion length for a single chat request."),
    "HB_LLM_PARALLEL": Setting(4, int, "Concurrent requests per model client."),
    "HB_TOKEN_BUDGET": Setting(3_000_000, int, "Total input and output tokens per process."),
    "HB_SOL_TOKENS": Setting(80000, int, "Total input and output tokens per solution per process."),
    "HB_HOURLY_TOKENS": Setting(95000, int, "Rolling input-token limit across clients sharing a quota database. Zero disables it."),
    "HB_QUOTA_DB": Setting("", str, "Path to the shared hourly quota database. Defaults to WORK/hourly_tokens.sqlite3."),
    "HB_QUOTA_WAIT": Setting(3600.0, float, "Maximum waiting time in seconds for quota on one API call."),
    "HB_LLM_TIMEOUT": Setting(300.0, float, "Maximum seconds for one model HTTP request."),
    "HB_STREAM": Setting(True, _flag, "Read text completions as server-sent events."),
    "HB_DEADLINE": Setting(0.0, float, "Hard run deadline as Unix time. Zero disables it."),
    "HB_WORKERS": Setting(max(1, os.cpu_count() or 2), int, "Local workers per task process."),
    "HB_DEFAULT_TL": Setting(2.0, float, "Default time limit in seconds."),
    "HB_DEFAULT_ML": Setting(256, int, "Default memory limit in MiB."),
    "HB_TLE_FACTOR": Setting(2.0, float, "Local timing multiplier when no judge threshold is available."),
    "HB_AUTHOR_SLACK": Setting(0.8, float, "Maximum fraction of the time limit allowed for the oracle."),
    "HB_STACK_MB": Setting(256, int, "Child process stack limit in MiB."),
    "HB_PROBLEMS_JSON": Setting("", str, "Judge metadata file containing exact task limits."),
    "HB_RAW_SECONDS": Setting(60.0, float, "Time for raw test generation."),
    "HB_STRESS_SECONDS": Setting(90.0, float, "Time for short generated tests."),
    "HB_MAX_SECONDS": Setting(60.0, float, "Time for large generated tests."),
    "HB_TARGETED_SECONDS": Setting(20.0, float, "Time per proposed generator."),
    "HB_SEED": Setting(0, int, "Run's random seed offset."),
    "HB_LLM_ROUNDS": Setting(3, int, "Maximum analysis rounds per solution."),
    "HB_RNG_REPEATS": Setting(5, int, "Fresh processes per shortlisted RNG input (minimum 2)."),
    "HB_LLM_HYPS": Setting(3, int, "Samples per analysis round."),
    "HB_ROLES": Setting(",".join(DEFAULT_ROLES), str, "Comma-separated list of roles."),
    "HB_ROLE_PARALLEL": Setting(lambda: 8 if setting("HB_DEADLINE") else 1, int, "Concurrent roles per solution."),
    "HB_CORPUS": Setting(True, _flag, "Enable test corpus reuse."),
    "HB_USE_PYPY": Setting(False, _flag, "Use pypy3 for Python submissions when available."),
    "HB_COV_OUT": Setting("", str, "Coverage output used by instrumentation subprocesses."),
    "HB_SMUT_COV": Setting(True, _flag, "Enable coverage selection for structural mutations."),
    "HB_SMUT_SECONDS": Setting(lambda: 2 * setting("HB_RAW_SECONDS"), float, "Time for structural mutations."),
    "HB_AGENT_STEPS": Setting(14, int, "Maximum tool-calling steps for a solution."),
    "HB_SCHEMA": Setting(False, _flag, "Enable tiny schema enumeration for input generation."),
    "HB_GUARANTEE_PROBES": Setting(True, _flag, "Check generated validators against constraints."),
    "HB_GEN_ENSEMBLE": Setting(2, int, "Number of generated test generators."),
    "HB_SAMPLES": Setting(3, int, "Sample count for generated tools under a deadline."),
    "HB_WORK": Setting("work", str, "Working and cache directory."),
    "HB_OUT": Setting("out", str, "Result directory."),
    "HB_BENCH_HOLDOUT": Setting("", str, "Held-out tasks excluded from benchmark construction."),
    "HB_BENCH_MANIFEST": Setting("", str, "Optional earlier benchmark manifest excluded from the hard benchmark."),
    "HB_HOLDOUT_PARQUET": Setting("data/cc_test.parquet", str, "CodeContests test parquet for building a held-out set."),
    # Launcher-only options are also listed here for config discovery.
    "HB_TIME_BUDGET": Setting(1800, int, "Batch wall-clock budget in seconds (maximum 1800), including verification and packaging."),
    "HB_FINAL_MARGIN": Setting(150, int, "Seconds reserved for final verification and submission."),
    "HB_FIRST_SUBMIT": Setting(300, int, "Seconds before the first intermediate submission."),
    "HB_SUBMIT_EVERY": Setting(240, int, "Delay between intermediate submissions, in seconds."),
    "HB_PASSES": Setting(3, int, "Maximum number of launcher passes."),
    "HB_RUN_DIR": Setting("hackbot_run", str, "Run output directory, relative to the launch directory."),
    "HB_CLIENT": Setting("", str, "Path to the official contest client."),
    "HB_SUBMIT_CMD": Setting("python client.py submit {zip}", str, "Archive submission command."),
    "HB_SUBMIT_RETRIES": Setting(10, int, "Maximum submission attempts."),
    "HB_SUBMIT_WAIT": Setting(360.0, float, "Seconds to wait for submission status."),
}

_UNSET = object()


def setting(name, default=_UNSET):
    """Resolve a setting from the current environment, optionally overriding its fallback."""
    entry = SETTINGS[name]
    value = os.environ.get(name)
    if value not in (None, ""):
        try:
            return entry.parse(value)
        except ValueError as exc:
            raise ValueError(f"Invalid value for {name}: {exc}") from exc
    if default is _UNSET:
        default = entry.default
    return default() if callable(default) else default


def _field(name):
    return field(default_factory=partial(setting, name))


@dataclass
class Config:
    api_base: str = _field("HB_API_BASE")
    api_key: str = _field("HB_KEY")
    model: str = _field("HB_MODEL")
    max_tokens: int = _field("HB_MAX_TOKENS")
    llm_parallel: int = _field("HB_LLM_PARALLEL")
    token_budget: int = _field("HB_TOKEN_BUDGET")
    workers: int = _field("HB_WORKERS")
    default_tl: float = _field("HB_DEFAULT_TL")
    default_ml: int = _field("HB_DEFAULT_ML")
    tle_factor: float = _field("HB_TLE_FACTOR")
    author_slack: float = _field("HB_AUTHOR_SLACK")
    stack_mb: int = _field("HB_STACK_MB")
    problems_json: str = _field("HB_PROBLEMS_JSON")
    raw_seconds: float = _field("HB_RAW_SECONDS")
    seed: int = _field("HB_SEED")
    stress_seconds: float = _field("HB_STRESS_SECONDS")
    max_seconds: float = _field("HB_MAX_SECONDS")
    llm_rounds: int = _field("HB_LLM_ROUNDS")
    llm_hypotheses: int = _field("HB_LLM_HYPS")
    targeted_seconds: float = _field("HB_TARGETED_SECONDS")
    roles: str = _field("HB_ROLES")
    sol_tokens: int = _field("HB_SOL_TOKENS")
    work_dir: str = _field("HB_WORK")
    out_dir: str = _field("HB_OUT")
    submit_cmd: str = _field("HB_SUBMIT_CMD")
    submit_pause: float = 31.0
    use_llm: bool = True
    only: list = field(default_factory=list)

    def token_limit_reached(self, used, limit):
        """In mathematical review, zero disables this local token ceiling."""
        if limit == 0 and math_profile(self.roles):
            return False
        return used >= limit
