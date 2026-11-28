"""Estimate Qwen tokens for a run without calling the model.

Inputs are measured from the real prompts (~3 UTF-8 bytes per token, an upper
estimate without the tokenizer). Outputs use planning sizes for one script.
"typical" = every script accepted on the first try; "worst" = every script
repaired twice (the history grows with each repair) and all 3 targeted
attempts spent.
"""
from __future__ import annotations

from . import author, targeted
from .llm import estimate_tokens as est

OUT_SCRIPT = 1500   # planned output of one generated script
OUT_TARGET = 2000
FEEDBACK = 300      # repair / feedback message


def _rounds(prompt: int, out: int, rounds: int) -> tuple[int, int]:
    """Input and output tokens for `rounds` calls in one growing conversation."""
    tin = sum(prompt + k * (out + FEEDBACK) for k in range(rounds))
    return tin, rounds * out


def problem_cost(p) -> dict:
    ref = p.reference.path.read_text(encoding="utf-8", errors="replace")
    sysm = est(author.SYSTEM)
    v = sysm + est(author.VALIDATOR_TASK.format(statement=p.statement))
    g = sysm + est(author.GEN_TASK.format(statement=p.statement, reference=ref))
    c = sysm + est(author.CHECKER_TASK.format(statement=p.statement, reference=ref, extra=""))
    typ_in, typ_out = v + g + c, 3 * OUT_SCRIPT
    worst = [_rounds(x, OUT_SCRIPT, 1 + author.MAX_REPAIRS) for x in (v, g, c)]
    per_sol = []
    for sid, prog in p.solutions.items():
        t = est(targeted.TASK.format(reply=targeted.REPLY_TOKENS, angle="logic", angle_text=targeted.ANGLES[0][1], tests=1000, tl=p.time_limit, tl3=p.time_limit * 3, seeds=targeted.GEN_SEEDS,
                                     statement=p.statement, reference=ref, name=prog.path.name,
                                     solution=prog.path.read_text(encoding="utf-8", errors="replace"))) + 20
        per_sol.append((sid, t, _rounds(t, OUT_TARGET, 1), _rounds(t, OUT_TARGET, targeted.ATTEMPTS)))
    return {"author_typical": (typ_in, typ_out),
            "author_worst": (sum(w[0] for w in worst), sum(w[1] for w in worst)),
            "targeted": per_sol}


def report(problems, open_by_task: dict[str, list[str]] | None, log=print):
    tot = {"a_typ": [0, 0], "a_worst": [0, 0], "t_one": [0, 0], "t_worst": [0, 0]}
    log(f"{'task':<6}{'author typical':>18}{'author worst':>18}{'targeted 1 try/sol':>22}{'open':>6}")
    for p in problems:
        c = problem_cost(p)
        opens = open_by_task.get(p.tid, list(p.solutions)) if open_by_task is not None else list(p.solutions)
        t1 = [sum(x[2][0] for x in c["targeted"] if x[0] in opens), sum(x[2][1] for x in c["targeted"] if x[0] in opens)]
        tw = [sum(x[3][0] for x in c["targeted"] if x[0] in opens), sum(x[3][1] for x in c["targeted"] if x[0] in opens)]
        avg = sum(x[1] for x in c["targeted"]) // max(1, len(c["targeted"]))
        log(f"{p.tid:<6}{c['author_typical'][0]:>10} / {c['author_typical'][1]:<5}"
            f"{c['author_worst'][0]:>10} / {c['author_worst'][1]:<5}"
            f"{'~' + str(avg) + ' in each':>22}{len(opens):>6}")
        for k, v in (("a_typ", c["author_typical"]), ("a_worst", c["author_worst"]), ("t_one", t1), ("t_worst", tw)):
            tot[k][0] += v[0]
            tot[k][1] += v[1]
    log("")
    log(f"author, typical (no repairs):         in {tot['a_typ'][0]:>7}  out {tot['a_typ'][1]:>6}")
    log(f"author, worst (2 repairs per script): in {tot['a_worst'][0]:>7}  out {tot['a_worst'][1]:>6}")
    log(f"targeted, 1 attempt per open sol.:    in {tot['t_one'][0]:>7}  out {tot['t_one'][1]:>6}")
    log(f"targeted, 3 attempts per open sol.:   in {tot['t_worst'][0]:>7}  out {tot['t_worst'][1]:>6}")
    log("quota: 100000 in / 500000 out per hour, 2000000 / 1000000 per stage")
