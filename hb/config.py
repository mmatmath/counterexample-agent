"""All knobs in one place. Every value can be overridden by an env var or a CLI flag."""
import os
from dataclasses import dataclass, field


def _env(name, default, cast=str):
    v = os.environ.get(name)
    return cast(v) if v not in (None, "") else default


@dataclass
class Config:
    # --- model API (OpenAI-compatible, see /help on the contest site) ---
    api_base: str = _env("HB_API_BASE", "https://hack-contest.hse-hack-club.ru")
    api_key: str = _env("HB_KEY", "")
    model: str = _env("HB_MODEL", "Qwen/Qwen3-Coder-Next")
    max_tokens: int = _env("HB_MAX_TOKENS", 16000, int)   # the contest model reasons at length before the code
    llm_parallel: int = _env("HB_LLM_PARALLEL", 4, int)     # simultaneous requests
    token_budget: int = _env("HB_TOKEN_BUDGET", 3_000_000, int)  # total tokens per model client

    # --- local execution ---
    workers: int = _env("HB_WORKERS", max(1, (os.cpu_count() or 2)), int)
    default_tl: float = _env("HB_DEFAULT_TL", 2.0, float)   # used if the statement has no TL
    default_ml: int = _env("HB_DEFAULT_ML", 256, int)       # MB
    tle_factor: float = _env("HB_TLE_FACTOR", 2.0, float)   # wrong sol must run > TL*factor to count as TLE locally
    author_slack: float = _env("HB_AUTHOR_SLACK", 0.8, float)  # author must fit in TL*slack, else test is "too heavy"
    stack_mb: int = _env("HB_STACK_MB", 256, int)           # stack limit for solutions (judge value unknown!)
    problems_json: str = _env("HB_PROBLEMS_JSON", "")       # output of `client.py problems` (exact TL / TLE threshold)
    raw_seconds: float = _env("HB_RAW_SECONDS", 60, float)  # per task: format-level fuzzing (anti-generator-bias)
    seed: int = _env("HB_SEED", 0, int)                     # RNG offset for repeated experiments; 0 = default

    # --- search budgets ---
    stress_seconds: float = _env("HB_STRESS_SECONDS", 90, float)   # per task, cheap random stress
    max_seconds: float = _env("HB_MAX_SECONDS", 60, float)         # per task, big tests (TLE/RE)
    llm_rounds: int = _env("HB_LLM_ROUNDS", 3, int)                # analyst->generator->feedback rounds per solution
    llm_hypotheses: int = _env("HB_LLM_HYPS", 3, int)              # analyst samples per round
    targeted_seconds: float = _env("HB_TARGETED_SECONDS", 20, float)  # stress time per targeted generator
    # LLM roles for solutions that survive the cheap phase, in this order (see hb/roles.py); "analyst" = baseline
    roles: str = _env("HB_ROLES", "tle,corpus,static,cov,smut,agent,worst,probe,lens,diverge,analyst")
    sol_tokens: int = _env("HB_SOL_TOKENS", 80000, int)   # LLM tokens (in+out) per surviving solution, all roles

    # --- paths ---
    work_dir: str = _env("HB_WORK", "work")
    out_dir: str = _env("HB_OUT", "out")

    # --- submission ---
    submit_cmd: str = _env("HB_SUBMIT_CMD", "python client.py submit {zip}")
    submit_pause: float = 31.0

    use_llm: bool = True
    only: list = field(default_factory=list)  # task ids to process

    def token_limit_reached(self, used, limit):
        """In mathematical review, zero disables this local token ceiling."""
        if limit == 0 and self.roles.strip() == "math_review":
            return False
        return used >= limit
