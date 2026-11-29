"""Hack search strategies, cheapest first. A solution leaves `alive` as soon as it is broken."""
import difflib
import json
import os
import re
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

from . import prompts as P
from .execute import compile_program, run
from .llm import BudgetExceeded, extract_code, extract_json


class State:
    """out/state.json — which solutions are hacked locally and which hacks were submitted."""

    def __init__(self, out_dir):
        self.path = os.path.join(out_dir, "state.json")
        self.lock = threading.Lock()
        self.data = json.load(open(self.path)) if os.path.exists(self.path) else {"hacks": {}}

    def save(self):
        with self.lock:
            tmp = self.path + ".tmp"
            json.dump(self.data, open(tmp, "w"), ensure_ascii=False, indent=1)
            os.replace(tmp, self.path)

    def hacked(self, key):
        return key in self.data["hacks"]


def code_diff(a_path, b_path, limit=80):
    def norm(p):
        return [l.rstrip() for l in open(p, encoding="utf-8", errors="replace").read().splitlines() if l.strip()]
    d = list(difflib.unified_diff(norm(a_path), norm(b_path), "author", "wrong", n=2, lineterm=""))
    return "\n".join(d) if 0 < len(d) <= limit else ""


_LEN_RE = re.compile(r"(\d[\d\s]*)\s*(?:десятичн\w*\s*)?(?:цифр|знак|символ|digits?|characters?|letters?)", re.I)


def length_bounds(statement):
    """Length bounds stated in the statement text, e.g. 'не превосходит 5000 цифр' -> {5000}."""
    out = set()
    for m in _LEN_RE.finditer(statement or ""):
        try:
            out.add(int(re.sub(r"\s", "", m.group(1))))
        except ValueError:
            pass
    return out


class Hunter:
    def __init__(self, cfg, llm, log, task, judge, gen, prep, state, statement):
        self.cfg, self.llm, self.log, self.task = cfg, llm, log, task
        self.judge, self.gen, self.prep, self.state = judge, gen, prep, state
        self.statement = statement[:30000]
        self.hack_dir = os.path.join(cfg.out_dir, "hacks")
        os.makedirs(self.hack_dir, exist_ok=True)
        self.alive = {s for s in judge.wrongs if not state.hacked(f"{task.id}-{s}")}
        self.lock = threading.Lock()
        self.seed_base = cfg.seed * 10 ** 7
        self.stress_summary = []      # (strategy, modes, tests) of every stress run on this task
        self.best_slowdown = {}       # sol -> best wrong/author time ratio seen on max tests
        self._facts = {}              # sol -> list of facts from real runs (fed back to the model)
        self.corpus = []              # shared search corpus: valid inputs that broke a sibling, were slow, or were
        self._corpus_seen = set()     # proposed by any role -> seeds for the `corpus` mutation role

    def add_corpus(self, inp):
        """Keep interesting VALID inputs (small enough to mutate) shared by all strategies and roles."""
        if not inp or len(inp) > 20000:
            return
        with self.lock:
            h = hash(inp)
            if h in self._corpus_seen:
                return
            self._corpus_seen.add(h)
            self.corpus.append(inp)
            if len(self.corpus) > 300:
                self.corpus.pop(0)

    # ---------------- speculative TLE candidates ----------------
    def offer_candidate(self, sol, inp, local_time, strategy, slot="candidates"):
        """Our machine is faster than the judge, so a valid input on which the wrong solution is merely SLOW
        locally may still be a TLE on the server. Keep the slowest one per solution (author must fit the TL —
        guaranteed by the callers via author_ok); `run.py candidates` submits them and the server decides."""
        ratio = local_time / max(self.judge.tle_limit, 1e-9)
        key = self.key(sol)
        self.add_corpus(inp)
        with self.lock:
            # environment-dependent candidates live in their own slot: they must never displace a real
            # timing candidate (the judge may not have that environment quirk at all)
            cands = self.state.data.setdefault(slot, {})
            if key in cands and cands[key]["ratio"] >= ratio:
                return
            d = os.path.join(self.cfg.out_dir, slot)
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, key + ".in"), "wb") as f:
                f.write(inp)
            cands[key] = {"ratio": round(ratio, 3), "local_time": round(local_time, 3), "threshold": self.judge.tle_limit,
                          "strategy": strategy, "size": len(inp), "t": time.time()}
        self.state.save()

    # ---------------- facts for the model ----------------
    def add_fact(self, sol, text):
        with self.lock:
            self._facts.setdefault(sol, []).append(text)

    def facts(self, sol, limit=10):
        out = []
        for strategy, modes, tests, target in self.stress_summary:
            if tests and (target is None or sol in target):
                out.append(f"- {tests} generated tests ({strategy}; modes {','.join(modes)}) gave the SAME answer "
                           f"for author and wrong solution")
        if sol in self.best_slowdown:
            out.append(f"- on maximal random tests the wrong solution was at most {self.best_slowdown[sol]:.1f}x "
                       f"slower than the author (time limit {self.judge.tl}s)")
        out += [f"- {f}" for f in self._facts.get(sol, [])[-limit:]]
        return "\n".join(out)

    # ---------------- bookkeeping ----------------
    def key(self, sol):
        return f"{self.task.id}-{sol}"

    def record(self, sol, inp, verdict, strategy, info):
        with self.lock:
            if sol not in self.alive:
                return
            self.alive.discard(sol)
        self.add_corpus(inp)
        path = os.path.join(self.hack_dir, self.key(sol) + ".in")
        open(path, "wb").write(inp)
        self.state.data["hacks"][self.key(sol)] = {"verdict": verdict, "strategy": strategy, "info": info,
                                                   "size": len(inp), "t": time.time(), "submitted": False}
        self.state.save()
        self.log.event("hack", task=self.task.id, sol=sol, verdict=verdict, strategy=strategy, info=info, size=len(inp))
        self.log.say(f"  [+] {self.key(sol)} {verdict} via {strategy} ({info})")

    def try_input(self, inp, strategy, sols=None):
        """Check one concrete input against alive solutions. Returns {sol: verdict} of NEW hacks."""
        sols = [s for s in (sols or list(self.alive)) if s in self.alive]
        if not sols or not inp.strip():
            return {}
        a, raw = self.judge.author_ok(inp)
        if a is None:
            return {}
        if self.judge.validate(inp)[0]:
            self.add_corpus(inp)
        found = {}
        for s in sols:
            v, _ = self.judge.verdict(s, inp, a)
            if v:
                cv, info = self.judge.confirm(s, inp)
                if cv:
                    self.record(s, inp, cv, strategy, info)
                    found[s] = cv
        return found

    # ---------------- strategy: statement samples ----------------
    def samples(self):
        for inp in self.prep.sample_inputs():
            self.try_input(inp, "samples")

    # ---------------- strategy: generator-driven stress ----------------
    def stress(self, gen, modes, seconds, strategy, sols=None, gen_args=None):
        """Run generator tests in parallel against alive solutions until time is up or all are broken."""
        if gen is None:
            return
        target = set(sols) if sols else None
        deadline = time.time() + seconds
        stats = {"tests": 0, "invalid_gen": 0, "author_rejects": 0}
        best_ratio = {}

        def alive_targets():
            return [s for s in self.alive if target is None or s in target]

        def job(seed, mode):
            args = gen_args(seed) if gen_args else (str(seed), mode)
            g = run(gen, b"", tl=10, ml_mb=2048, args=args)
            if not g.ok or not g.out.strip():
                return "gen_fail", None, []
            a, _ = self.judge.author_ok(g.out)
            if a is None:
                return "author", None, []
            hits = []
            for s in alive_targets():
                v, w = self.judge.verdict(s, g.out, a)
                if v:
                    hits.append((s, v))
                elif mode == "max" and a.time > 0.01:
                    r = w.time / a.time
                    if r > best_ratio.get(s, 0):
                        best_ratio[s] = r
            return "ok", g.out, hits

        seed = self.seed_base
        with ThreadPoolExecutor(self.cfg.workers) as ex:
            pending = set()
            while time.time() < deadline and alive_targets():
                while len(pending) < self.cfg.workers * 2:
                    mode = modes[seed % len(modes)]
                    pending.add(ex.submit(job, seed, mode))
                    seed += 1
                done, pending = wait(pending, return_when=FIRST_COMPLETED)
                for fut in done:
                    status, inp, hits = fut.result()
                    stats["tests"] += 1
                    if status == "gen_fail":
                        stats["invalid_gen"] += 1
                    elif status == "author":
                        stats["author_rejects"] += 1
                    for s, v in hits:
                        if s in self.alive:
                            cv, info = self.judge.confirm(s, inp)
                            if cv:
                                self.record(s, inp, cv, strategy, info)
            for f in pending:
                f.cancel()
        self.seed_base = seed + 1
        self.stress_summary.append((strategy, list(modes), stats["tests"] - stats["invalid_gen"] - stats["author_rejects"],
                                    set(target) if target else None))
        for k, v in best_ratio.items():
            self.best_slowdown[k] = max(v, self.best_slowdown.get(k, 0))
        self.log.event("stress", task=self.task.id, strategy=strategy, modes=list(modes), seconds=seconds,
                       alive_after=sorted(self.alive), best_slowdown={k: round(v, 1) for k, v in best_ratio.items()}, **stats)

    # ---------------- strategy: format-level fuzzing (anti generator bias) ----------------
    def tiny_enum(self, seconds, limit=None, strategy="tiny_enum"):
        """Exhaustive tiny inputs from the declarative schema (after master/native.py): boundary values of every
        field, repeat counts 0..3. The schema is only a GENERATOR here; validity is decided by the validator and the
        author (author_ok), as for every other strategy. Pure CPU after the one-time schema extraction."""
        from . import schema as S
        sch = getattr(self, "tiny_schema", None)
        if sch is None or self.judge.validator is None or not self.alive:
            return
        limit = limit or int(os.environ.get("HB_TINY_MAX", 400))
        cands = [c.encode() for c in S.enumerate_inputs(sch, limit=limit)]
        deadline = time.time() + seconds
        stats = {"tests": 0, "invalid": 0, "candidates": len(cands)}

        def job(inp):
            if time.time() > deadline or not self.alive:
                return "skip", inp, []
            if not self.judge.validate(inp)[0]:
                return "invalid", inp, []
            a, _ = self.judge.author_ok(inp)
            if a is None:
                return "invalid", inp, []
            self.add_corpus(inp)
            return "ok", inp, [(s, v) for s in list(self.alive) for v in [self.judge.verdict(s, inp, a)[0]] if v]

        with ThreadPoolExecutor(self.cfg.workers) as ex:
            for st, inp, hits in ex.map(job, cands):
                if st != "skip":
                    stats["tests" if st == "ok" else st] += 1
                for s, v in hits:
                    if s in self.alive:
                        cv, info = self.judge.confirm(s, inp)
                        if cv:
                            self.record(s, inp, cv, strategy, info)
        self.stress_summary.append((strategy, ["schema"], stats["tests"], None))
        self.log.event("stress", task=self.task.id, strategy=strategy, seconds=seconds, alive_after=sorted(self.alive),
                       **stats)

    def stress_raw(self, seconds, strategy="raw_fuzz", use_corpus=None, corpus_only=False):
        """LLM generators sample 'meaningful' instances (consistent buildings, connected nice graphs ...) and miss
        valid-but-weird inputs (contradictory data, degenerate values). Here we keep the token LAYOUT of samples /
        small generated tests and re-draw the integers from a small/boundary distribution; the validator decides
        what is allowed. Pure CPU, no LLM."""
        import random as _r
        import re as _re
        if self.judge.validator is None:
            return
        num = _re.compile(rb"-?\d+")
        if use_corpus is None:
            use_corpus = os.environ.get("HB_CORPUS", "1") != "0"   # switch for ablations
        seeds = [] if corpus_only else list(self.prep.sample_inputs())
        if use_corpus:
            with self.lock:
                seeds += list(self.corpus)
        if self.gen is not None and not corpus_only:
            for s in range(12):
                g = run(self.gen, b"", tl=10, ml_mb=2048, args=(str(900000 + s + 1000 * self.cfg.seed), ("tiny", "small")[s % 2]))
                if g.ok and g.out.strip() and len(g.out) < 4000:
                    seeds.append(g.out)
        seeds = [s for s in seeds if num.search(s)]
        if not seeds:
            return
        # value vocabulary: small numbers + every number seen in the seeds (+-1): bounds like n, 10^6 show up there
        seen = set()
        for s in seeds:
            seen.update(int(m.group()) for m in num.finditer(s))
        special = {2**31 - 1, 2**31, 2**32, 2**53 + 1, 2**63 - 1, 10**9 + 7, 10**18}   # overflow / float precision
        vocab = sorted({v + d for v in seen for d in (-1, 0, 1)} | set(range(0, 7)) | special |
                       getattr(self, "extra_vocab", set()))
        rnd = _r.Random(1234 + 7919 * self.cfg.seed)
        # boundary LENGTHS: 32/64-bit type limits, the CPython 4300-digit int<->str limit, and every length bound
        # stated in THIS statement ("не более K цифр", "at most K digits") -- nothing task-specific in the code
        lengths = [10, 11, 19, 20, 4301] + sorted({k + d for k in length_bounds(self.statement) for d in (-1, 0)
                                                   if 1 < k + d <= 200000})

        def draw(v):
            x = rnd.random()
            if x < 0.04:
                L = rnd.choice(lengths + [2 * len(str(abs(v))) + 1])
                return int(str(rnd.randint(1, 9)) + "".join(rnd.choice("0123456789") for _ in range(L - 1)))
            if x < 0.45:
                return rnd.randint(1, 5)
            if x < 0.6:
                return rnd.choice(vocab)
            if x < 0.75:
                return v + rnd.choice((-1, 1))
            if x < 0.85:
                return rnd.randint(0, max(2, 2 * abs(v)))
            return v

        def mutate(b):
            toks = list(num.finditer(b))
            p = rnd.choice((0.2, 0.5, 1.0))
            out, last = [], 0
            changed = False
            for m in toks:
                v = int(m.group())
                nv = draw(v) if rnd.random() < p else v
                changed |= nv != v
                out.append(b[last:m.start()] + str(nv).encode())
                last = m.end()
            out.append(b[last:])
            return b"".join(out) if changed else None

        def mutate_relation(b):
            """Field relations (after master/native.py integer_relations): set one number equal to a nearby
            number, or to it +-1 -- exact equalities and 'just on either side' cases that break < vs <=,
            touching intervals, equal keys. Pure CPU; the validator decides what is allowed."""
            toks = [m for m in num.finditer(b) if len(m.group()) <= 19]
            if len(toks) < 2:
                return None
            i = rnd.randrange(len(toks))
            near = [j for j in range(max(0, i - 8), min(len(toks), i + 9)) if j != i]
            j = rnd.choice(near)
            nv = int(toks[j].group()) + rnd.choice((0, 0, 1, -1))
            if nv == int(toks[i].group()):
                return None
            m = toks[i]
            return b[:m.start()] + str(nv).encode() + b[m.end():]

        deadline = time.time() + seconds
        stats = {"tests": 0, "invalid": 0, "dup": 0, "relation_tests": 0}
        seen_inp = set()

        rel_share = float(os.environ.get("HB_REL_SHARE", 0.25))   # 0 = old behaviour (ablation)

        def job(_):
            rel = rnd.random() < rel_share
            inp = (mutate_relation if rel else mutate)(rnd.choice(seeds))
            if inp is None or inp in seen_inp:
                return "dup", None, [], rel
            seen_inp.add(inp)
            if not self.judge.validate(inp)[0]:
                return "invalid", None, [], rel
            a, _ = self.judge.author_ok(inp)
            if a is None:
                return "invalid", None, [], rel
            hits = [(s, v) for s in list(self.alive) for v in [self.judge.verdict(s, inp, a)[0]] if v]
            hit_sols = {s for s, _ in hits}
            for s in list(self.alive):
                if s not in hit_sols and self.judge.strict_env_failure(s, inp):
                    # breaks only in the strict environment -> server-checked candidate (top priority)
                    # prefer the LONGEST number: the judge's limit is unknown (a 4526-digit probe was not enough)
                    longest = max(len(m.group()) for m in num.finditer(inp))
                    self.offer_candidate(s, inp, self.judge.tle_limit * (1 + longest / 1e5), "env_strict_int_digits",
                                        slot="env_candidates")
            return "ok", inp, hits, rel

        with ThreadPoolExecutor(self.cfg.workers) as ex:
            while time.time() < deadline and self.alive:
                for st, inp, hits, rel in ex.map(job, range(self.cfg.workers * 2)):
                    stats["tests" if st == "ok" else st] += 1
                    stats["relation_tests"] += st == "ok" and rel
                    for s, v in hits:
                        if s in self.alive:
                            cv, info = self.judge.confirm(s, inp)
                            if cv:
                                self.record(s, inp, cv, strategy + ("_rel" if rel else ""), info)
                if stats["dup"] > 50 * (stats["tests"] + stats["invalid"] + 1):
                    break   # tiny input space exhausted
        self.stress_summary.append((strategy, ["raw"], stats["tests"], None))
        self.log.event("stress", task=self.task.id, strategy=strategy, seconds=seconds, alive_after=sorted(self.alive),
                       **stats)

    # ---------------- strategy: LLM analyst + targeted generators ----------------
    def llm_hunt(self, sol):
        if self.llm is None:
            return
        wrong_path = self.judge.wrongs[sol].src
        correct = open(self.task.correct, encoding="utf-8", errors="replace").read()[:15000]
        wrong = open(wrong_path, encoding="utf-8", errors="replace").read()[:15000]
        diff = code_diff(self.task.correct, wrong_path)
        diff_txt = f"\n=== DIFF author -> wrong (the bug is most likely here) ===\n{diff}\n=== END ===\n" if diff else ""
        facts = []
        for rnd in range(self.cfg.llm_rounds):
            if sol not in self.alive:
                return
            fb = P.FEEDBACK_MISS.format(facts="\n".join(facts[-8:])) if facts else ""
            prompt = P.ANALYST.format(tl=self.judge.tl, statement=self.statement, correct=correct, wrong=wrong,
                                      diff=diff_txt, feedback=fb)
            msgs = self.prep.msgs(prompt)
            with ThreadPoolExecutor(self.cfg.llm_hypotheses) as ex:
                texts = list(ex.map(lambda i: self.llm.chat(msgs, temperature=0.8, sample=rnd * 10 + i,
                                                            tag=f"{self.key(sol)}:analyst"),
                                    range(self.cfg.llm_hypotheses)))
            hyps = []
            for t in texts:
                js = extract_json(t)
                if isinstance(js, dict):
                    js = [js]
                if isinstance(js, list):
                    hyps += [h for h in js if isinstance(h, dict)]
            self.log.event("analyst", task=self.task.id, sol=sol, round=rnd, hypotheses=len(hyps),
                           kinds=[h.get("kind") for h in hyps])
            # 1) concrete small tests suggested by the model — free to check
            for h in hyps:
                test = (h.get("test") or "").strip()
                if not test:
                    continue
                inp = test.encode() + b"\n"
                ok, why = self.judge.validate(inp)
                if not ok:
                    facts.append(f"- test for '{h.get('bug')}' is INVALID: {why.strip()[:150]}")
                    continue
                if self.try_input(inp, f"llm_direct_{h.get('kind', '?')}", [sol]):
                    return
                a = self.judge.run_author(inp)
                w = self.judge.run_wrong(sol, inp)
                facts.append(f"- hypothesis '{h.get('bug')}': input {test[:120]!r} -> author {a.out[:80]!r}, "
                             f"wrong {w.out[:80]!r} (same, not a counterexample)")
            # 2) targeted generators for the distinct hypotheses
            seen = set()
            for h in hyps[:4]:
                if sol not in self.alive:
                    return
                bug = str(h.get("bug", ""))[:300]
                if bug in seen:
                    continue
                seen.add(bug)
                tg = self._targeted_gen(sol, h, wrong, rnd)
                if tg is None:
                    facts.append(f"- generator for '{bug}' failed to produce valid tests")
                    continue
                self.stress(tg, ("t",), self.cfg.targeted_seconds, f"llm_targeted_{h.get('kind', '?')}", [sol],
                            gen_args=lambda s: (str(s),))
                if sol in self.alive:
                    facts.append(f"- {self.cfg.targeted_seconds:.0f}s of tests from a generator for '{bug}' "
                                 f"({h.get('generator_idea', '')[:150]}) did not break it")

    def _targeted_gen(self, sol, h, wrong, rnd):
        prompt = P.TARGETED.format(statement=self.statement, constraints=self.prep.constraints, wrong=wrong,
                                   kind=h.get("kind", "WA"), bug=h.get("bug", ""), idea=h.get("generator_idea", ""),
                                   feedback="")
        text = self.llm.chat(self.prep.msgs(prompt), temperature=0.6, sample=rnd, tag=f"{self.key(sol)}:tgen")
        lang, code = extract_code(text, prefer=("python", "py"))
        if not code or lang != "py":
            return None
        d = os.path.join(self.prep.wdir, "tgen")
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, f"tgen_{sol}_{abs(hash(code)) % 10**8}.py")
        open(path, "w").write(code)
        p = compile_program(path, self.prep.build, "tgen")
        g = run(p, b"", tl=10, ml_mb=2048, args=("1",))
        if not g.ok or not self.judge.validate(g.out)[0]:
            return None
        return p
