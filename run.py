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

from hb.config import Config
from hb.compare import same_answer
from hb.execute import CompileError, compile_program, run
from hb.hunt import Hunter, State
from hb.judge import Judge
from hb.llm import LLM, BudgetExceeded
from hb.log import Log
from hb.prepare import Prep
from hb.roles import Roles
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
        probs = json.load(open(path))["problems"]
    except Exception:
        return None
    for p in probs:
        if str(p.get("group")) == str(task_id):
            return {"tl": float(p["time_limit_seconds"]), "ml": int(p.get("memory_limit_mib", 256)),
                    "threshold": float(p.get("tl_threshold_seconds") or 2 * float(p["time_limit_seconds"])),
                    "input_bytes": int(p.get("input_limit_bytes") or 0)}
    return None


def setup_task(cfg, llm, log, task):
    """Compile everything and prepare validator/generator/checker. Returns (Hunter, Prep) or None."""
    wdir = os.path.join(cfg.work_dir, f"task_{task.id}")
    build = os.path.join(wdir, "build")
    statement = read_text(task.statement) if task.statement else ""
    try:
        author = compile_program(task.correct, build, "author")
    except CompileError as e:
        log.say(f"task {task.id}: AUTHOR does not compile:\n{e}")
        return None
    wrongs = {}
    for s, p in task.wrong.items():
        try:
            wrongs[s] = compile_program(p, build, f"wrong{s}")
        except CompileError as e:
            log.say(f"task {task.id}: wrong {s} does not compile: {str(e)[:300]}")
    prep = Prep(cfg, llm, log, task, statement, wdir)
    spec = prep.get_spec()
    tl, ml = float(spec["time_limit_sec"]), int(spec["memory_limit_mb"])
    # Sample trust. A sample is used (validator self-check, generator seeds, direct hacks) only if it is
    # consistent with the author. The author crashing on a sample, or disagreeing with ALL samples while the
    # statement does not allow several answers, means the samples were extracted wrongly (e.g. a multi-test
    # example split at blank lines without its "t" line): such samples would teach the validator to accept
    # invalid inputs. Disagreement on SOME samples means several correct answers -> a checker is required.
    samples = [s for s in spec.get("samples") or [] if isinstance(s, dict) and s.get("input")]
    multi_text = bool(MULTI_RE.search(statement))
    good, mismatch, crashed, same_shape = [], [], [], True
    for s in samples:
        r = run(author, s["input"].strip().encode() + b"\n", tl=max(tl * 3, 5), ml_mb=ml)
        if not r.ok:
            crashed.append(s)
        elif s.get("output") and not same_answer(s["output"].encode(), r.out):
            mismatch.append(s)
            shape = lambda b: [len(x.split()) for x in b.strip().splitlines()]
            same_shape &= shape(s["output"].encode()) == shape(r.out)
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
    prep.spec = spec
    # The LLM often says "multiple answers" for any task with special outputs. Without textual evidence in the
    # statement AND with all samples matching the author exactly, trust exact comparison (no LLM checker).
    if MULTI_RE.search(statement) and not spec.get("multiple_answers"):
        # the LLM said "one answer" but the statement allows several: exact comparison would give FALSE WA
        log.say(f"task {task.id}: statement allows several answers ({MULTI_RE.search(statement).group(0)!r}) -> checker")
        spec["multiple_answers"] = True
        prep.spec = spec
    elif spec.get("multiple_answers") and not MULTI_RE.search(statement):
        samples_ok = [s for s in spec.get("samples") or [] if isinstance(s, dict) and s.get("output")]
        if samples_ok and all(same_answer(s["output"].encode(),
                                          run(author, s["input"].strip().encode() + b"\n", tl=max(tl * 3, 5)).out)
                              for s in samples_ok):
            log.say(f"task {task.id}: LLM claimed multiple answers, statement does not say so -> exact comparison")
            spec["multiple_answers"] = False
            prep.spec = spec
    # Exact limits from the judge (client.py problems) beat anything parsed from the statement.
    srv = server_limits(cfg, task.id)
    tle_limit = None
    if srv:
        tl, ml, tle_limit = srv["tl"], srv["ml"], srv["threshold"]
        log.say(f"task {task.id}: server limits TL={tl}s TLE-threshold={tle_limit}s ML={ml}MB")
    validator = prep.get_validator()
    gen = prep.get_generator(validator, author, tl)
    checker = prep.get_checker(author, gen, tl)
    judge = Judge(cfg, task.id, author, wrongs, tl, ml, validator, checker)
    if validator is not None and int(os.environ.get("HB_VALIDATORS", "1")) >= 2:
        try:   # an independent second validator: inputs must satisfy both (off by default)
            v2 = prep.get_validator(name="validator_2.py", offset=5)
            judge.extra_validators = [v2] if v2 is not None else []
        except Exception as e:
            log.event("error", task=task.id, where="validator_2", err=repr(e))
    try:
        judge.schema = prep.get_schema()          # veto layer: only with HB_SCHEMA=1
    except Exception as e:   # optional second validator: never let it break the run
        log.event("error", task=task.id, where="schema", err=repr(e))
    tiny_schema = None
    if os.environ.get("HB_TINY", "1") == "1":   # the schema as a SOURCE of tiny inputs (validator still decides)
        try:
            tiny_schema = judge.schema or prep.get_schema(force=True)
        except Exception as e:
            log.event("error", task=task.id, where="tiny_schema", err=repr(e))
    try:
        judge.naive = prep.get_naive(author, tl)
    except Exception as e:   # a second judge is optional: never let it break the run
        log.event("error", task=task.id, where="naive", err=repr(e))
    from hb.judge import output_shapes
    judge.sample_shapes = output_shapes(s["output"] for s in spec.get("samples") or []
                                        if isinstance(s, dict) and s.get("output"))
    eps = statement_eps(statement)
    if eps:
        judge.eps = max(eps, 1e-9)
        log.say(f"task {task.id}: answer tolerance from the statement: {judge.eps:g}")
    if checker is not None:
        judge.extra_checkers = prep.extra_checkers()
    if tle_limit:
        judge.tle_limit = tle_limit
    if srv and srv.get("input_bytes"):
        judge.max_input_bytes = srv["input_bytes"]
    if spec.get("multiple_answers") and checker is None:
        judge.wa_trusted = False
        log.say(f"task {task.id}: multiple answers and no checker -> only RE/TLE hacks")
    log.event("setup", task=task.id, tl=tl, ml=ml, validator=validator is not None, generator=gen is not None,
              checker=checker is not None, multiple_answers=bool(spec.get("multiple_answers")),
              wrong=sorted(wrongs), samples=len(prep.sample_inputs()))
    log.say(f"task {task.id}: TL={tl}s ML={ml}MB validator={'yes' if validator else 'NO'} "
            f"gen={'yes' if gen else 'NO'} checker={'yes' if checker else '-'}")
    h = Hunter(cfg, llm, log, task, judge, gen, prep, State(cfg.out_dir), statement)
    h.tiny_schema = tiny_schema
    return h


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
        for name, fn in (("samples", lambda: h.samples()),
                         ("tiny_enum", lambda: h.tiny_enum(float(os.environ.get("HB_TINY_SECONDS", 30)))),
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
    # ---- phase 2: roles for whatever survived (CPU-only roles also run without an LLM) ----
    from hb.roles import CPU_ROLES
    if llm or any(r.strip() in CPU_ROLES for r in cfg.roles.split(",")):
        # Solutions are hunted concurrently (the LLM is the bottleneck, not the CPU). CPU workers are split
        # between concurrent hunts so that wall-clock kills do not produce false TLEs under oversubscription.
        jobs = [(h, sol) for h in hunters for sol in sorted(h.alive)]
        # all surviving solutions in parallel (up to 6); the LLM client's semaphore + concurrency-limit waits
        # throttle the actual API usage, so this only removes idle time (CPU roles run while others wait for the LLM)
        conc = max(1, min(len(jobs), 6))
        sub_cfg = copy.copy(cfg)
        sub_cfg.workers = max(2, cfg.workers // max(conc, 1))
        for h in hunters:
            h.cfg = sub_cfg

        roles = [r.strip() for r in cfg.roles.split(",") if r.strip()]
        if not llm:
            roles = [r for r in roles if r in CPU_ROLES]

        def one(job):
            h, sol = job
            R = Roles(h)
            for role in roles:
                if sol not in h.alive:
                    break
                _dl = float(os.environ.get("HB_DEADLINE", 0) or 0)
                if _dl and time.time() > _dl - 60:     # the run's time budget (jury limit) is almost over
                    log.say(f"{h.key(sol)}: time budget of the run is over, stop roles")
                    break
                while llm and role not in CPU_ROLES and llm.quota_blocked() and sol in h.alive:
                    # model quota exhausted: do not idle, keep stressing this solution with the generator ensemble
                    log.say(f"{h.key(sol)}: model quota exhausted, CPU stress while waiting")
                    log.event("quota_cpu", task=h.task.id, sol=sol, role=role)
                    try:
                        if h.gen is not None:
                            h.stress(h.gen, ("tiny", "small", "edge", "max"), 60, "stress_quota_wait", sols=[sol])
                        else:
                            time.sleep(60)
                    except Exception as e:
                        log.event("error", task=h.task.id, sol=sol, where="quota_cpu", err=repr(e))
                        time.sleep(30)
                if sol not in h.alive:
                    break
                if llm and role not in CPU_ROLES and llm.used(h.key(sol)) >= cfg.sol_tokens:
                    log.say(f"{h.key(sol)}: token budget per solution spent ({llm.used(h.key(sol))}), skip {role}")
                    log.event("sol_budget", task=h.task.id, sol=sol, role=role, used=llm.used(h.key(sol)))
                    continue
                log.say(f"=== {h.key(sol)}: role {role}")
                t0 = time.time()
                try:
                    if role == "analyst":
                        h.llm_hunt(sol)
                    else:
                        getattr(R, role)(sol)
                except BudgetExceeded as e:
                    log.say(f"token budget exhausted: {e}")
                    return
                except Exception as e:
                    log.say(f"{h.key(sol)}: role {role} failed: {e!r}")
                    log.event("error", task=h.task.id, sol=sol, where=role, err=repr(e))
                log.event("role_done", task=h.task.id, sol=sol, role=role, seconds=round(time.time() - t0, 1),
                          hacked=sol not in h.alive)
                if sol not in h.alive:
                    log.say(f"  [+] {h.key(sol)} broken by role {role}")

        with ThreadPoolExecutor(conc) as ex:
            list(ex.map(one, jobs))
        if do_submit:
            submit(cfg, state, log)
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
    for key, c in sorted(cands.items(), key=lambda kv: -kv[1].get("median_ratio", kv[1]["ratio"])):
        if key in state.data["hacks"] or srv.get(key) == "HACKED":
            continue
        if c.get("server_verdict"):
            continue
        if c.get("median_ratio", c["ratio"]) < a.min_ratio:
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


def measure_candidate(judge, prep, sol, inp, reps=3):
    """TLE-candidate re-measurement (after master/timing.py). The wrong solution and the author run in ALTERNATING
    order (machine noise hits both alike) and medians are compared. CONTROL: the same wrong solution on the smallest
    trusted sample. If the candidate is not clearly slower than the control, the slowness does not depend on the
    input (start-up / precomputation, cf. master/fib93_research on 9-3): a heavier input will not help, only the
    judge's speed decides."""
    from statistics import median
    w, a = [], []
    for r in range(reps):
        if r % 2:
            w.append(judge.run_wrong(sol, inp).time)
            a.append(judge.run_author(inp).time)
        else:
            a.append(judge.run_author(inp).time)
            w.append(judge.run_wrong(sol, inp).time)
    ctrl = None
    samples = sorted(prep.sample_inputs(), key=len)
    if samples:
        ctrl = median(judge.run_wrong(sol, samples[0]).time for _ in range(reps))
    mw = median(w)
    return {"median_time": round(mw, 3), "author_median": round(median(a), 3),
            "median_ratio": round(mw / max(judge.tle_limit, 1e-9), 3),
            "control_time": None if ctrl is None else round(ctrl, 3),
            "input_dependent": None if ctrl is None else bool(mw >= 1.5 * ctrl + 0.05)}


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
    cands = state.data.get("candidates", {})
    cand_by_task = collections.defaultdict(list)
    for key in sorted(cands):
        if key not in hacks:
            tid, sol = key.rsplit("-", 1)
            cand_by_task[tid].append((key, sol))
    for tid in set(cand_by_task) - set(by_task):
        by_task[tid] = []
    for tid, items in sorted(by_task.items(), key=lambda x: int(x[0]) if x[0].isdigit() else x[0]):
        if tid not in tasks:
            continue
        h = setup_task(cfg, None, log, tasks[tid])
        if h is None:
            continue
        judge = h.judge
        for key, sol in cand_by_task.get(tid, []):   # TLE candidates: medians + control input
            f = os.path.join(cfg.out_dir, "candidates", key + ".in")
            if sol not in judge.wrongs or not os.path.exists(f):
                continue
            m = measure_candidate(judge, h.prep, sol, open(f, "rb").read())
            cands[key].update(m)
            dep = {True: "input-dependent", False: "NOT input-dependent (control is as slow)", None: "no control"}
            print(f"{key:6s} TLE-candidate median {m['median_time']}s = {m['median_ratio']:.0%} of threshold, "
                  f"author {m['author_median']}s, control {m['control_time']}s -> {dep[m['input_dependent']]}")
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
    json.dump(res, open(os.path.join(cfg.out_dir, "verify.json"), "w"), indent=1)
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
    ap.add_argument("--roles", help="comma list, in order: tle,probe,lens,diverge,analyst (default from HB_ROLES)")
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
