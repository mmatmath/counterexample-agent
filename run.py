#!/usr/bin/env python3
"""hackbot — baseline hack agent.

  python run.py inspect --tasks TASKS_DIR          # check task discovery (do this first!)
  python run.py hunt    --tasks TASKS_DIR          # find hacks, save to out/hacks/*.in
  python run.py all     --tasks TASKS_DIR          # hunt + submit after the cheap phase and at the end
  python run.py pack                               # build the ZIP from out/hacks
  python run.py submit  [--cmd "python client.py submit {zip}"]
  python run.py report                             # summary for the defence
  python run.py verify                             # re-check every saved hack (fresh runs, no LLM)

Useful flags: --only 3,7   --no-llm   --stress-seconds 120   --workers 8
"""
import argparse
import collections
import copy
import json
import re
from concurrent.futures import ThreadPoolExecutor
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
if hasattr(sys, "set_int_max_str_digits"):
    sys.set_int_max_str_digits(0)   # the harness itself handles huge numbers (boundary-length fuzzing)

from hb.config import Config, setting
from hb.compare import same_answer
from hb.execute import CompileError, compile_program, run
from hb.hunt import Hunter, State
from hb.judge import Judge, output_shapes
from hb.llm import LLM, BudgetExceeded
from hb.log import Log
from hb.prepare import Prep
from hb.roles import Roles
from hb.role_names import ALL_ROLES, CPU_ROLES
from hb.submit import pack, submit
from hb.tasks import discover, read_text


def build_cfg(a):
    cfg = Config()
    for k in ("workers", "stress_seconds", "max_seconds", "llm_rounds", "token_budget", "work_dir", "out_dir", "roles"):
        v = getattr(a, k, None)
        if v is not None:
            setattr(cfg, k, v)
    if getattr(a, "cmd", None):
        cfg.submit_cmd = a.cmd
    cfg.use_llm = not getattr(a, "no_llm", False)
    cfg.only = [x.strip() for x in (getattr(a, "only", "") or "").split(",") if x.strip()]
    os.makedirs(cfg.out_dir, exist_ok=True)
    os.makedirs(cfg.work_dir, exist_ok=True)
    return cfg


def cmd_inspect(a, cfg, log):
    for t in discover(a.tasks):
        print(f"task {t.id}: dir={t.dir}")
        print(f"   statement: {t.statement or '!!! NOT FOUND'}")
        print(f"   correct  : {t.correct or '!!! NOT FOUND'}")
        for s, p in sorted(t.wrong.items()):
            print(f"   wrong {s}  : {p}")
        if len(t.wrong) != 5:
            print(f"   !!! {len(t.wrong)} wrong solutions found (expected 5) — add task.json if needed")


MULTI_RE = re.compile(
    r"(выведите любо|вывести любо|можно вывести любо|выведите любой из|любой из них|любую из них|любое из них|"
    r"любой правильный|любой подходящий|допускается вывести любо|"
    r"(?:выв\w*|печат\w*)[^.\n]{0,60}в любом порядке|в любом порядке[^.\n]{0,40}(?:выв|печат)|"
    r"если (?:таких|ответов|решений)[^.\n]{0,40}несколько|несколько (?:правильных |возможных |оптимальных )?(?:ответов|решений)|"
    r"(?:print|output)\s+any\b|(?:print|output)[^.\n]{0,60}\bin any order|"
    r"any (?:valid|correct|possible|optimal) (?:answer|solution)|"
    r"(?:multiple|several) (?:possible |correct |optimal |valid )?(?:answers|solutions))",
    re.I)
# float answers: "absolute or relative error ... 10^{-6}", "погрешность не более 1e-4"
EPS_RE = re.compile(r"(?:error|погрешност)[^.\n]{0,120}?(?:10\s*\^\s*\{?\s*-\s*(\d+)|1e-(\d+)|10\s*[−-]\s*(\d+)|0\.(0*1)\b)",
                    re.I)


def statement_eps(statement):
    """Answer tolerance stated in the statement (largest one), else None."""
    best = None
    for m in EPS_RE.finditer(statement or ""):
        k = next((g for g in m.groups() if g), None)
        if k is None:
            continue
        eps = 10.0 ** -(len(k) if set(k) <= {"0", "1"} and k.endswith("1") and m.group(4) else int(k))
        best = eps if best is None else max(best, eps)
    return best


def server_limits(cfg, task_id):
    """Per-task limits from `client.py problems` saved as JSON (HB_PROBLEMS_JSON). Task id = problem group."""
    path = cfg.problems_json
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            records = json.load(f)["problems"]
        for record in records:
            if str(record.get("group")) == str(task_id):
                tl = float(record["time_limit_seconds"])
                return {
                    "tl": tl,
                    "ml": int(record.get("memory_limit_mib", 256)),
                    "threshold": float(record.get("tl_threshold_seconds") or 2 * tl),
                    "input_bytes": int(record.get("input_limit_bytes") or 0),
                }
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return None


def output_shape(data):
    return [len(line.split()) for line in data.strip().splitlines()]


def trust_samples(spec, statement, author, tl, ml, task, log):
    """Keep extracted examples that can be reconciled with the reference and output contract."""
    samples = [s for s in spec.get("samples") or [] if isinstance(s, dict) and s.get("input")]
    multi_text = bool(MULTI_RE.search(statement))
    good, mismatch, crashed, same_shape = [], [], [], True
    for s in samples:
        r = run(author, s["input"].strip().encode() + b"\n", tl=max(tl * 3, 5), ml_mb=ml)
        if not r.ok:
            crashed.append(s)
        elif s.get("output") and not same_answer(s["output"].encode(), r.out):
            mismatch.append(s)
            same_shape &= output_shape(s["output"].encode()) == output_shape(r.out)
        else:
            good.append(s)
    if crashed:
        log.say(f"task {task.id}: author fails on {len(crashed)} extracted sample(s) -> dropped (bad extraction)")
    if mismatch and not good and not multi_text and same_shape and spec.get("multiple_answers"):
        # same answer SHAPE as every sample (e.g. another valid colouring): several correct answers, the samples
        # are fine -> keep them and use a checker
        log.say(f"task {task.id}: author differs from every sample with the same answer shape -> multiple answers")
    elif mismatch and not good and not multi_text:
        log.say(f"task {task.id}: author disagrees with every sample, statement allows one answer -> samples dropped")
        mismatch = []
    elif mismatch:
        if not spec.get("multiple_answers"):
            log.say(f"task {task.id}: author output differs from some samples -> multiple answers")
        spec["multiple_answers"] = True
    if len(good) + len(mismatch) != len(samples):
        spec["samples"] = good + mismatch
        log.event("samples_dropped", task=task.id, kept=len(good) + len(mismatch), total=len(samples))


def detect_multi(spec, statement, author, tl, task, log):
    # The LLM often says "multiple answers" for any task with special outputs. Without textual evidence in the
    # statement AND with all samples matching the author exactly, trust exact comparison (no LLM checker).
    if MULTI_RE.search(statement) and not spec.get("multiple_answers"):
        # the LLM said "one answer" but the statement allows several: exact comparison would give FALSE WA
        log.say(f"task {task.id}: statement allows several answers ({MULTI_RE.search(statement).group(0)!r}) -> checker")
        spec["multiple_answers"] = True
    elif spec.get("multiple_answers") and not MULTI_RE.search(statement):
        samples_ok = [s for s in spec.get("samples") or [] if isinstance(s, dict) and s.get("output")]
        if samples_ok and all(same_answer(s["output"].encode(),
                                          run(author, s["input"].strip().encode() + b"\n", tl=max(tl * 3, 5)).out)
                              for s in samples_ok):
            log.say(f"task {task.id}: LLM claimed multiple answers, statement does not say so -> exact comparison")
            spec["multiple_answers"] = False


def setup_task(cfg, llm, log, task, verify=False):
    """Prepare the local judge and the search tools for one problem."""
    wdir = os.path.join(cfg.work_dir, f"task_{task.id}")
    build = os.path.join(wdir, "build")
    statement = read_text(task.statement) if task.statement else ""
    try:
        author = compile_program(task.correct, build, "author")
    except CompileError as exc:
        log.say(f"task {task.id}: reference failed to compile: {exc}")
        return None
    wrongs = {}
    for sol, path in task.wrong.items():
        try:
            wrongs[sol] = compile_program(path, build, f"wrong{sol}")
        except CompileError as exc:
            log.say(f"task {task.id}: solution {sol} failed to compile: {exc}")
    prep = Prep(cfg, llm, log, task, statement, wdir)
    spec = prep.get_spec()
    tl, ml = float(spec["time_limit_sec"]), int(spec["memory_limit_mb"])
    trust_samples(spec, statement, author, tl, ml, task, log)
    detect_multi(spec, statement, author, tl, task, log)
    prep.spec = spec
    limits = server_limits(cfg, task.id)
    if limits:
        tl, ml = limits["tl"], limits["ml"]
        log.say(f"task {task.id}: server limits TL={tl}s TLE-threshold={limits['threshold']}s ML={ml}MB")

    validator = gen = checker = None
    try:
        with prep.overlap_proposals():
            validator = prep.get_validator()
            gen = prep.get_generator(validator, author, tl)
            checker = prep.get_checker(author, gen, tl)
    except Exception as exc:
        log.event("error", task=task.id, where="prepare", err=repr(exc))
        log.say(f"task {task.id}: tool preparation stopped: {exc!r}")
        if verify or not setting("HB_DEADLINE"):
            raise
    judge = Judge(cfg, task.id, author, wrongs, tl, ml, validator, checker)
    if limits:
        judge.tle_limit = limits["threshold"]
        judge.max_input_bytes = limits["input_bytes"] or judge.max_input_bytes
    judge.sample_shapes = output_shapes(s["output"] for s in spec.get("samples") or []
                                        if isinstance(s, dict) and s.get("output"))
    eps = statement_eps(statement)
    if eps:
        judge.eps = max(eps, 1e-9)
    if checker is not None:
        judge.extra_checkers = prep.extra_checkers()
    if spec.get("multiple_answers") and checker is None:
        judge.wa_trusted = False
        log.say(f"task {task.id}: multiple answers and no checker; WA comparison disabled")
    log.event("setup", task=task.id, tl=tl, ml=ml, validator=bool(validator), generator=bool(gen),
              checker=bool(checker), multiple_answers=bool(spec.get("multiple_answers")),
              wrong=sorted(wrongs), samples=len(prep.sample_inputs()))
    log.say(f"task {task.id}: TL={tl}s ML={ml}MB validator={'yes' if validator else 'NO'} "
            f"gen={'yes' if gen else 'NO'} checker={'yes' if checker else '-'}")
    return Hunter(cfg, llm, log, task, judge, gen, prep, State(cfg.out_dir), statement)


def run_solution_roles(h, sol, selected, parallel, llm, log):
    """Dispatch the configured strategies for one still-open solution."""
    role_set = Roles(h)
    deadline = setting("HB_DEADLINE")
    key = h.key(sol)

    def run_role(name):
        if sol not in h.alive or (deadline and time.time() >= deadline - 60):
            return
        if llm and name not in CPU_ROLES and h.cfg.token_limit_reached(llm.used(key), h.cfg.sol_tokens):
            log.event("sol_budget", task=h.task.id, sol=sol, role=name, used=llm.used(key))
            return
        log.say(f"=== {key}: role {name}")
        start = time.monotonic()
        try:
            getattr(role_set, name)(sol)
        except BudgetExceeded as exc:
            log.say(f"{key}: budget reached for {name}: {exc}")
        except Exception as exc:
            log.event("error", task=h.task.id, sol=sol, where=name, err=repr(exc))
            log.say(f"{key}: role {name} failed: {exc!r}")
        log.event("role_done", task=h.task.id, sol=sol, role=name,
                  seconds=round(time.monotonic() - start, 1), solution_solved=sol not in h.alive)

    for name in selected:
        if name in CPU_ROLES:
            run_role(name)
    model_roles = [name for name in selected if name not in CPU_ROLES]
    if parallel <= 1 or len(model_roles) <= 1:
        for name in model_roles:
            run_role(name)
    else:
        with ThreadPoolExecutor(min(parallel, len(model_roles))) as pool:
            list(pool.map(run_role, model_roles))


def run_roles(hunters, cfg, llm, log):
    selected = [r.strip() for r in cfg.roles.split(",") if r.strip()]
    unknown = sorted(set(selected) - set(ALL_ROLES))
    if unknown:
        raise ValueError(f"unknown roles: {', '.join(unknown)}")
    if not llm:
        selected = [name for name in selected if name in CPU_ROLES]
    jobs = [(h, sol) for h in hunters for sol in sorted(h.alive)]
    if not jobs or not selected:
        return
    concurrency = min(len(jobs), 6)
    worker_cfg = copy.copy(cfg)
    worker_cfg.workers = max(2, cfg.workers // concurrency)
    for h in hunters:
        h.cfg = worker_cfg
    parallel = setting("HB_ROLE_PARALLEL", default=8 if setting("HB_DEADLINE") else 1)
    with ThreadPoolExecutor(concurrency) as pool:
        futures = [pool.submit(run_solution_roles, h, sol, selected, parallel, llm, log) for h, sol in jobs]
        for future in futures:
            future.result()


def cmd_hunt(a, cfg, log, do_submit=False):
    llm = LLM(cfg, log) if cfg.use_llm else None
    if llm and not cfg.api_key:
        log.say("HB_KEY is empty: set the team key (export HB_KEY=...) or use --no-llm")
        return
    tasks = [t for t in discover(a.tasks) if not cfg.only or t.id in cfg.only]
    state = State(cfg.out_dir)
    hunters = []
    t_start = time.time()
    # ---- phase 1: preparation + cheap strategies on every task ----
    for t in tasks:
        log.say(f"=== task {t.id}: prepare")
        try:
            h = setup_task(cfg, llm, log, t)
        except BudgetExceeded as e:
            log.say(f"token budget exhausted: {e}")
            break
        except Exception as e:  # never let one task kill the run
            log.say(f"task {t.id}: setup failed: {e!r}")
            log.event("error", task=t.id, where="setup", err=repr(e))
            continue
        if h is None:
            continue
        h.state = state
        hunters.append(h)
        # every cheap strategy is isolated: one crashing strategy must never kill the whole run (final: no restarts)
        def tiny_enum():
            if setting("HB_SCHEMA") and h.judge.validator is not None:
                for data in h.prep.tiny_inputs():
                    if not h.alive:
                        break
                    h.try_input(data, "tiny_enum")

        for name, fn in (("samples", h.samples), ("tiny_enum", tiny_enum),
                         ("stress_small", lambda: h.stress(h.gen, ("tiny", "small", "edge", "tiny", "small"),
                                                          cfg.stress_seconds, "stress_small")),
                         ("raw_fuzz", lambda: cfg.raw_seconds > 0 and h.stress_raw(cfg.raw_seconds)),
                         ("stress_max", lambda: h.stress(h.gen, ("max", "edge"), cfg.max_seconds, "stress_max"))):
            if not h.alive:
                break
            try:
                fn()
            except Exception as e:
                log.say(f"task {t.id}: {name} failed: {e!r}")
                log.event("error", task=t.id, where=name, err=repr(e))
        log.say(f"task {t.id}: alive after cheap phase: {sorted(h.alive) or 'none'}")
    if do_submit:
        submit(cfg, state, log)
    run_roles(hunters, cfg, llm, log)
    total = sum(len(h.judge.wrongs) for h in hunters)
    log.say(f"done in {time.time() - t_start:.0f}s: {len(state.data['hacks'])} hacks / {total} solutions; "
            f"tokens used: {llm.tokens if llm else 0}")
    if do_submit:
        submit(cfg, state, log)


def cmd_candidates(a, cfg, log):
    """Submit the slowest-found inputs of solutions that are NOT broken yet (locally or on the server).
    The judge is slower than our machine, so 'slow but under the local threshold' can still be a TLE there.
    Every verdict is stored; HACKED ratios give a lower bound of the judge slowdown factor."""
    from hb import server
    state = State(cfg.out_dir)
    cands = state.data.get("candidates", {})
    srv = server.progress()
    todo = {}
    for key, c in sorted(cands.items(), key=lambda kv: -kv[1]["ratio"]):
        if key in state.data["hacks"] or srv.get(key) == "HACKED":
            continue
        if c.get("server_verdict"):
            continue
        if c["ratio"] < a.min_ratio:
            log.say(f"candidate {key}: ratio {c['ratio']} < {a.min_ratio}, skipped")
            continue
        todo[key] = os.path.join(cfg.out_dir, "candidates", key + ".in")
    if not todo:
        log.say("no candidates to submit")
        return
    log.say(f"submitting TLE candidates: " + ", ".join(f"{k} (local {cands[k]['local_time']}s = "
                                                       f"{cands[k]['ratio']:.0%} of threshold)" for k in todo))
    if a.dry:
        return
    res = server.submit_files(todo, cfg.out_dir, log, label="tlecand")
    calib = state.data.setdefault("judge_speed", {"min_factor": None, "max_factor": None})
    for k, v in res.items():
        cands[k]["server_verdict"] = v
        f = 1 / max(cands[k]["ratio"], 1e-9)
        if v == "HACKED":
            calib["min_factor"] = max(calib["min_factor"] or 0, round(f, 2))
            state.data["hacks"][k] = {"verdict": "TLE(server)", "strategy": "candidate_" + cands[k]["strategy"],
                                      "info": f"local {cands[k]['local_time']}s, judge TLE", "size": cands[k]["size"],
                                      "t": time.time(), "submitted": True}
            import shutil
            os.makedirs(os.path.join(cfg.out_dir, "hacks"), exist_ok=True)
            shutil.copy(todo[k], os.path.join(cfg.out_dir, "hacks", k + ".in"))
        log.say(f"  {k}: {v}  (local {cands[k]['local_time']}s, {cands[k]['ratio']:.0%} of threshold)")
    state.save()
    log.say(f"judge speed calibration: {calib}")


def cmd_report(a, cfg, log):
    state = State(cfg.out_dir)
    hacks = state.data["hacks"]
    by_strat = collections.Counter(v["strategy"] for v in hacks.values())
    by_verdict = collections.Counter(v["verdict"] for v in hacks.values())
    print(f"hacks: {len(hacks)}  submitted: {sum(v.get('submitted', False) for v in hacks.values())}")
    print("by strategy:", dict(by_strat.most_common()))
    print("by verdict :", dict(by_verdict.most_common()))
    logp = os.path.join(cfg.out_dir, "log.jsonl")
    if os.path.exists(logp):
        tin = tout = 0
        alive = {}
        for line in open(logp, encoding="utf-8"):
            e = json.loads(line)
            if e["kind"] == "llm":
                tin += e.get("tokens_in", 0)
                tout += e.get("tokens_out", 0)
            if e["kind"] == "stress":
                alive[e["task"]] = e["alive_after"]
        print(f"tokens: in={tin} out={tout}")
        left = {k: [s for s in v if f"{k}-{s}" not in hacks] for k, v in alive.items()}
        print("not hacked:", {k: v for k, v in left.items() if v})


def cmd_verify(a, cfg, log):
    """Independent re-check of out/hacks/*.in: format sanity, validator, author within TL, the wrong solution
    fails with the same verdict class in REPEATED fresh runs. Uses only cached tools (no LLM calls).
    Writes out/verify.json; `pack` skips hacks marked unstable."""
    state = State(cfg.out_dir)
    hacks = state.data["hacks"]
    tasks = {t.id: t for t in discover(a.tasks)}
    res, bad = {}, 0
    by_task = collections.defaultdict(list)
    for key in sorted(hacks):
        tid, sol = key.rsplit("-", 1)
        by_task[tid].append((key, sol))
    for tid, items in sorted(by_task.items(), key=lambda x: int(x[0]) if x[0].isdigit() else x[0]):
        if tid not in tasks:
            continue
        try:
            h = setup_task(cfg, None, log, tasks[tid], verify=True)
            if h is None:
                raise ValueError("task setup failed")
        except Exception as e:
            log.event("error", task=tid, where="verify_setup", err=repr(e))
            for key, _ in items:
                res[key] = {"verdict": hacks[key]["verdict"], "rechecks": [], "notes": [str(e)], "stable": False}
                hacks[key]["verified"] = False
            bad += len(items)
            continue
        judge = h.judge
        for key, sol in items:
            inp = open(os.path.join(cfg.out_dir, "hacks", key + ".in"), "rb").read()
            notes = []
            if b"\r" in inp:
                notes.append("CR in input")
            if not inp.endswith(b"\n"):
                notes.append("no trailing newline")
            try:
                inp.decode("ascii")
            except UnicodeDecodeError:
                notes.append("non-ASCII bytes")
            want = hacks[key]["verdict"].split("(")[0]
            got = []
            for _ in range(2):
                v, why = judge.confirm(sol, inp) if sol in judge.wrongs else (None, "no such solution")
                got.append(v or f"none: {why}")
            if hacks[key]["strategy"].startswith("strict_env"):
                stable = True   # environment-specific by design, checked by strict_env_failure()
            else:
                stable = all(g == want for g in got)
            res[key] = {"verdict": want, "rechecks": got, "notes": notes, "stable": stable}
            hacks[key]["verified"] = stable
            bad += not stable
            print(f"{key:6s} {want:4s} {'OK ' if stable else 'BAD'} rechecks={got} {' '.join(notes)}")
    state.save()
    with open(os.path.join(cfg.out_dir, "verify.json"), "w", encoding="utf-8") as f:
        json.dump(res, f, indent=1)
    print(f"verified {len(res) - bad}/{len(res)} hacks stable")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["inspect", "hunt", "all", "pack", "submit", "report", "candidates", "verify"])
    ap.add_argument("--min-ratio", type=float, default=0.25,
                    help="candidates: submit only if local time >= ratio * judge TLE threshold")
    ap.add_argument("--tasks", default="tasks")
    ap.add_argument("--only", default="")
    ap.add_argument("--no-llm", action="store_true")
    ap.add_argument("--workers", type=int)
    ap.add_argument("--stress-seconds", type=float)
    ap.add_argument("--max-seconds", type=float)
    ap.add_argument("--llm-rounds", type=int)
    ap.add_argument("--roles", help="comma-separated roles, including math_review (default from HB_ROLES)")
    ap.add_argument("--token-budget", type=int)
    ap.add_argument("--work-dir")
    ap.add_argument("--out-dir")
    ap.add_argument("--cmd", help="submit command template, {zip} is replaced by the archive path")
    ap.add_argument("--dry", action="store_true", help="submit: only build the ZIP")
    a = ap.parse_args()
    cfg = build_cfg(a)
    log = Log(os.path.join(cfg.out_dir, "log.jsonl"))
    if a.command == "inspect":
        cmd_inspect(a, cfg, log)
    elif a.command == "hunt":
        cmd_hunt(a, cfg, log)
    elif a.command == "all":
        cmd_hunt(a, cfg, log, do_submit=True)
    elif a.command == "pack":
        z, keys = pack(cfg, State(cfg.out_dir), only_new=False)
        print(z or "no hacks yet", keys)
    elif a.command == "submit":
        submit(cfg, State(cfg.out_dir), log, dry=a.dry)
    elif a.command == "report":
        cmd_report(a, cfg, log)
    elif a.command == "candidates":
        cmd_candidates(a, cfg, log)
    elif a.command == "verify":
        cmd_verify(a, cfg, log)


if __name__ == "__main__":
    main()
