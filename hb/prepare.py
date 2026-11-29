"""Per-task preparation: spec, validator, generator, checker — each LLM-written and SELF-CHECKED.

Manual override: put gen.py / validator.py / checker.py into the task folder and they are used as-is.
"""

import json
import os
import re
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from pathlib import Path

from . import prompts as P
from . import schema
from .role_names import MATH_ROLES
from .config import setting
from .execute import compile_program, run
from .llm import BudgetExceeded, extract_code, extract_json

MODES = ("tiny", "small", "edge", "max")


MATH_GENERATOR = """Design a seeded generator of mathematically diverse legal inputs for this olympiad problem.

Statement
{statement}

Extracted constraints (check these against the full statement)
{constraints}

Interface: python3 gen.py SEED MODE prints exactly one complete valid input to stdout.
Use random.Random(int(SEED)) for reproducibility and vary both structure and values across seeds.
Implement these modes inside the legal domain, respecting aggregate limits across cases:
- tiny: cover the smallest legal instances, ties and boundary values; include cases easy to verify by hand.
- small: vary ordering, ties, signs, dimensions and symmetry when the statement permits them.
- edge: construct inputs backwards from different solution structures, for example an optimum in the interior
  or at an endpoint, several optimal witnesses, alternating segments, or feasible and infeasible instances.
- max: scale several mathematically distinct constructions to the largest legal instances that fit the input
  size limit. Use buffered output and finish generation in under three seconds.

Use the provided Python library via import genlib as G when applicable. It provides G.array(n, lo, hi, rng, kind),
G.permutation(n, rng), G.weights(k, lo, hi, rng, kind='random'), G.split_sum(total, parts, rng),
G.tree_edges(n, rng, shape), G.connected_graph(n, m, rng),
G.dag_edges(n, m, rng), G.string(n, rng, alphabet, kind), G.lines(*rows), and G.edges_text(edges).
Implement the exact input grammar, including all guarantees and sums of sizes. Explain how the constructions
stay valid in at most ten lines, then return the complete generator in one Python code block.
{feedback}"""

MATH_GENERATOR_FOCI = (
    "Cover small exact instances and legal boundary values systematically.",
    "Build families backwards from contrasting feasible answers, optima or witnesses.",
    "Construct combinatorially different families; vary symmetry, order and multiplicities where applicable.",
)


def _regex_limits(statement):
    tl = ml = None
    m = re.search(
        r"(?:time limit|ограничение по времени|лимит времени|лимиты[^\n:]{0,40}:)[^\d\n]{0,40}(\d+(?:[.,]\d+)?)\s*(мс|ms|с|s|сек|sec|секунд|second)",
        statement,
        re.I,
    )
    if m:
        tl = float(m.group(1).replace(",", "."))
        if m.group(2).lower() in ("мс", "ms"):
            tl /= 1000
    m = re.search(
        r"(?:memory limit|ограничение по памяти|лимит памяти|секунд\w*\s*cpu,)[^\d\n]{0,40}(\d+)\s*(миб|мб|mib|mb|megabytes|мегабайт)",
        statement,
        re.I,
    )
    if m:
        ml = int(m.group(1))
    return tl, ml


_IN_LABEL = re.compile(r"(ввод|входные|input|stdin)", re.I)
_OUT_LABEL = re.compile(r"(вывод|выходные|output|stdout|ответ)", re.I)


def plain_samples(statement):
    """Examples written as plain text: 'Input' <block> 'Output' <block> (Codeforces style)."""
    m = re.search(r"\n\s*(examples?|пример\w*)\s*\n", statement, re.I)
    if not m:
        return []
    tail = statement[m.end() :]
    tail = re.split(r"\n\s*(note|notes|примечани\w*)\s*\n", tail, flags=re.I)[0]
    parts = re.split(r"\n?\s*(input|output|входные данные|выходные данные|ввод|вывод)\s*\n", "\n" + tail, flags=re.I)
    samples, cur = [], None
    for i in range(1, len(parts) - 1, 2):
        label, body = parts[i].lower(), parts[i + 1].strip("\n")
        if label in ("input", "входные данные", "ввод"):
            cur = body
        elif cur is not None and body.strip():
            samples.append({"input": cur.strip() + "\n", "output": body.strip() + "\n"})
            cur = None
    return [s for s in samples if s["input"].strip()]


def regex_samples(statement):
    """Deterministic sample extraction from markdown: ``` blocks labelled Ввод/Вывод (Input/Output).
    Falls back to pairing consecutive code blocks after a 'Пример/Example' heading."""
    blocks = [(m.start(), m.group(1)) for m in re.finditer(r"```[^\n]*\n(.*?)```", statement, flags=re.S)]
    if not blocks:
        return plain_samples(statement)
    labelled, prev_end = [], 0
    for start, body in blocks:
        ctx = statement[max(prev_end, start - 120) : start]
        kind = None
        mi, mo = list(_IN_LABEL.finditer(ctx)), list(_OUT_LABEL.finditer(ctx))
        if mi or mo:  # the label closest to the block wins
            kind = "in" if (mi[-1].start() if mi else -1) > (mo[-1].start() if mo else -1) else "out"
        labelled.append((kind, body))
        prev_end = start + len(body)
    samples = []
    if all(k is not None for k, _ in labelled):
        cur = None
        for k, body in labelled:
            if k == "in":
                cur = body
            elif cur is not None:
                samples.append({"input": cur, "output": body})
                cur = None
    if not samples:
        first = re.search(r"#+\s*(пример|example|sample)", statement, re.I)
        tail = [b for s, b in blocks if first and s > first.start()]
        samples = [{"input": tail[i], "output": tail[i + 1]} for i in range(0, len(tail) - 1, 2)]
    return [s for s in samples if s["input"].strip()]


def negative_probes(samples):
    """Deterministic malformed inputs derived from the first sample: with an extra line of tokens appended,
    and truncated to its first line. For fixed-size formats both are invalid."""
    if not samples:
        return []
    s = samples[0]
    lines = s.strip().split(b"\n")
    out = [("the sample with an extra line '1 1 1' appended", s.rstrip() + b"\n1 1 1\n")]
    if len(lines) >= 2 and len(lines[0].split()) < len(s.split()):
        out.append(("the sample truncated to its first line", lines[0] + b"\n"))
    return out


def perturbed_outputs(out: bytes):
    """Corrupted versions of a correct answer that a correct checker almost always rejects."""
    res = []
    m = re.search(rb"-?\d+", out)
    if m:
        v = int(m.group())
        res.append(("its first number changed by +1", out[: m.start()] + str(v + 1).encode() + out[m.end() :]))
    toks = out.split()
    if len(toks) >= 2:
        cut = out.rstrip()
        res.append(("its last token removed", cut[: cut.rfind(toks[-1])].rstrip() + b"\n"))
    res.append(("an extra line appended", out.rstrip() + b"\n1\n"))
    # Substituting a middle word exercises positional constraints in a constructed answer.
    words = [m for m in re.finditer(rb"[A-Za-z]+", out)]
    kinds = sorted({m.group() for m in words})
    if len(words) >= 3 and len(kinds) >= 2:
        m = words[len(words) // 2]
        other = next(k for k in kinds if k != m.group())
        res.append(("a middle word replaced by another word", out[: m.start()] + other + out[m.end() :]))
    return res


def ensemble_dispatcher(paths):
    """gen.py that forwards `SEED MODE` to one of several generators, round-robin by seed."""
    return (
        "import sys, runpy, zlib\n"
        f"GENS = {[os.path.abspath(p) for p in paths]!r}\n"
        "a = sys.argv[1] if len(sys.argv) > 1 else '0'\n"
        "i = (int(a) if a.lstrip('-').isdigit() else zlib.crc32(a.encode())) % len(GENS)\n"
        "sys.argv = [GENS[i]] + sys.argv[1:]\n"
        "runpy.run_path(GENS[i], run_name='__main__')\n"
    )


def _write_code(path, code):
    if "genlib" in code and "_GENLIB_DIR" not in code:  # generators may import hb/genlib.py
        code = (
            "import sys as _s; _GENLIB_DIR = %r; _s.path.insert(0, _GENLIB_DIR)\n"
            % os.path.dirname(os.path.abspath(__file__))
        ) + code
    with open(path, "w", encoding="utf-8") as f:
        f.write(code)
    return path


_GUARANTEE = re.compile(
    r"гарантир|guarantee|различн|distinct|не пересека|do not (?:intersect|overlap)|не совпада|"
    r"попарно|pairwise|связн|connected|\btree\b|дерев|перестановк|permutation|"
    r"сумма[^.]{0,60}не превыша|sum of[^.]{0,60}(?:does not|doesn't) exceed|существует|exists",
    re.I,
)


def statement_guarantees(statement, cap=14):
    """Sentences of the statement that state a guarantee / structural condition: a checklist for the validator."""
    text = re.sub(r"\$+", "", statement)
    out = []
    for sent in re.split(r"(?<=[.!?])\s+|\n+", text):
        sent = sent.strip(" *-#")
        if 12 < len(sent) < 400 and _GUARANTEE.search(sent) and sent not in out:
            out.append(sent)
    return "\n".join(f"- {x}" for x in out[:cap]) or "- (none found automatically: read the statement)"


class Prep:
    def __init__(self, cfg, llm, log, task, statement, wdir):
        self.cfg, self.llm, self.log, self.task = cfg, llm, log, task
        self.statement = statement[:30000]
        self.wdir = wdir
        self.build = os.path.join(wdir, "build")
        os.makedirs(self.build, exist_ok=True)
        self.spec = {}
        self._proposal_pool = None
        self._initial_proposals = {}
        self._guarantee_job = None

    def msgs(self, user):
        return [{"role": "system", "content": P.SYSTEM}, {"role": "user", "content": user}]

    @property
    def constraints(self):
        c = self.spec.get("constraints") or []
        fmt = self.spec.get("input_format") or ""
        return (fmt + "\n" + "\n".join(f"- {x}" for x in c)).strip() or "(see statement)"

    # ---------------- spec ----------------
    def get_spec(self):
        path = os.path.join(self.wdir, "spec.json")
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                self.spec = json.load(f)
            return self.spec
        spec = {}
        if self.llm:
            for s in range(2):
                spec = (
                    extract_json(
                        self.llm.chat(
                            self.msgs(P.SPEC.format(statement=self.statement)),
                            temperature=0.2,
                            sample=s,
                            tag=f"{self.task.id}:spec",
                        )
                    )
                    or {}
                )
                if isinstance(spec, dict) and spec:
                    break
        if not isinstance(spec, dict):
            spec = {}
        rtl, rml = _regex_limits(self.statement)
        # regex first: it is deterministic, the LLM sometimes misreads limits
        spec["time_limit_sec"] = rtl or spec.get("time_limit_sec") or self.cfg.default_tl
        spec["memory_limit_mb"] = rml or spec.get("memory_limit_mb") or self.cfg.default_ml
        rs = regex_samples(self.statement)
        if rs:  # deterministic parse beats the LLM copy (which may drop newlines/spaces)
            spec["samples"] = rs
        spec.setdefault("samples", [])
        spec.setdefault("multiple_answers", False)
        self.spec = spec
        with open(path, "w", encoding="utf-8") as f:
            json.dump(spec, f, ensure_ascii=False, indent=1)
        return spec

    def sample_inputs(self):
        out = []
        for s in self.spec.get("samples") or []:
            if isinstance(s, dict) and s.get("input"):
                out.append(s["input"].strip().encode() + b"\n")
        return out

    @contextmanager
    def overlap_proposals(self):
        """Generate independent first drafts early; normal validation and checker selection remain ordered."""
        if not (self.llm and self.cfg.llm_parallel > 1 and setting("HB_DEADLINE") and self._math_generators()):
            yield
            return
        pool = ThreadPoolExecutor(self.cfg.llm_parallel)
        self._proposal_pool = pool
        try:

            def missing(name):
                return not any((Path(folder) / (name + ".py")).is_file() for folder in (self.task.dir, self.wdir))

            if missing("validator"):
                if setting("HB_GUARANTEE_PROBES"):
                    self._guarantee_job = pool.submit(self.guarantee_violations)
                self._initial_proposals["validator"] = self._schedule_code(
                    pool, self._validator_prompt(""), 2, "validator", 0
                )
            if missing("gen"):
                prompt, n, perspectives = self._generator_query("", max(1, setting("HB_GEN_ENSEMBLE")))
                self._initial_proposals["gen"] = self._schedule_code(pool, prompt, n, "gen", 0, perspectives)
            if self.spec.get("multiple_answers") and missing("checker"):
                prompt = P.CHECKER.format(statement=self.statement, feedback="")
                self._initial_proposals["checker"] = self._schedule_code(pool, prompt, 2, "checker", 0)
            yield
        finally:
            # Running calls have their own HTTP deadline and only publish to the model cache. Never wait for a
            # discarded validator response before starting the search; cancel every proposal still in the queue.
            self._initial_proposals.clear()
            self._guarantee_job = None
            self._proposal_pool = None
            pool.shutdown(wait=False, cancel_futures=True)

    def _validator_prompt(self, feedback):
        return P.VALIDATOR.format(
            statement=self.statement,
            constraints=self.constraints,
            guarantees=statement_guarantees(self.statement),
            feedback=feedback,
        )

    # ---------------- validator ----------------
    def get_validator(self):
        """Use the supplied input validator or the single locally accepted validator."""
        build = os.path.join(self.build, "validator")
        cached = os.path.join(self.wdir, "validator.py")
        manual = os.path.join(self.task.dir, "validator.py")
        for source in (manual, cached):
            if os.path.isfile(source):
                return compile_program(source, build, "validator")
        if not self.llm:
            return None
        os.makedirs(build, exist_ok=True)
        samples = self.sample_inputs()
        negatives = negative_probes(samples)
        if setting("HB_GUARANTEE_PROBES"):
            negatives += (
                self._guarantee_job.result() if self._guarantee_job is not None else self.guarantee_violations()
            )
        feedback, fallback = "", None
        for attempt in range(3):
            cands = self._sample_code(
                self._validator_prompt(feedback),
                n=2,
                tag="validator",
                attempt=attempt,
            )
            problems, lax = [], []
            for code in cands:
                p = compile_program(_write_code(os.path.join(build, "candidate.py"), code), build, "validator")
                bad = []
                for i, s in enumerate(samples):
                    r = run(p, s, tl=10, ml_mb=2048)
                    if not r.ok:
                        bad.append(f"sample {i + 1} REJECTED (it is valid!): {r.err.decode(errors='replace')[-300:]}")
                if run(p, b"", tl=10, ml_mb=2048).ok:
                    bad.append("empty input was ACCEPTED (must be rejected)")
                if bad:
                    problems.extend(bad)
                    continue
                # negative probes (idea from the claude-baseline branch): malformed variants of a sample must be
                # rejected too. Soft: a lax validator is kept as a fallback, at most one repair round is spent on it.
                accepted = [
                    f"{why}, was ACCEPTED but it is malformed:\n{inp.decode(errors='replace')[:300]!r}"
                    for why, inp in negatives
                    if run(p, inp, tl=10, ml_mb=2048).ok
                ]
                if not accepted:
                    _write_code(cached, code)
                    self.log.event(
                        "prep", task=self.task.id, what="validator", attempt=attempt, ok=True, negatives=len(negatives)
                    )
                    return compile_program(cached, build, "validator")
                fallback = fallback or code
                lax.extend(accepted)
            if fallback and attempt >= 1:
                break
            feedback = (
                "\nYour previous validator was wrong:\n"
                + "\n".join((problems + lax)[:6])
                + "\nFix it (check the exact number of tokens / lines the format requires).\n"
            )
            self.log.event(
                "prep", task=self.task.id, what="validator", attempt=attempt, ok=False, problems=(problems + lax)[:6]
            )
        if fallback:
            _write_code(cached, fallback)
            self.log.event("prep", task=self.task.id, what="validator", ok=True, lax=True)
            return compile_program(cached, build, "validator")
        return None

    def guarantee_violations(self):
        """Small inputs that each violate one guarantee of the statement (written by the model, cached)."""
        if getattr(self, "_gviol", None) is not None:
            return self._gviol
        self._gviol = []
        g = statement_guarantees(self.statement)
        if not self.llm or g.startswith("- (none"):
            return self._gviol
        try:
            text = self.llm.chat(
                self.msgs(P.GUARANTEE_VIOLATIONS.format(statement=self.statement, guarantees=g)),
                temperature=0.3,
                tag=f"{self.task.id}:gviol",
            )
        except (OSError, RuntimeError, BudgetExceeded) as e:
            self.log.event("error", task=self.task.id, where="gviol", err=repr(e))
            return self._gviol
        fence = chr(96) * 3
        for m in re.finditer(r"###\s*violates:\s*(.+?)\n\s*" + fence + r"[a-z]*\n(.*?)" + fence, text, re.S):
            inp = m.group(2).strip()
            if inp and len(inp) < 5000:
                self._gviol.append(
                    (f"input that violates the guarantee '{m.group(1).strip()[:150]}'", inp.encode() + b"\n")
                )
        self.log.event("prep", task=self.task.id, what="guarantee_violations", n=len(self._gviol))
        return self._gviol

    # ---------------- generator ----------------
    def _math_generators(self):
        return bool(MATH_ROLES.intersection(role.strip() for role in self.cfg.roles.split(",")))

    def _generator_query(self, feedback, remaining):
        math = self._math_generators()
        template = MATH_GENERATOR if math else P.GENERATOR
        prompt = template.format(statement=self.statement, constraints=self.constraints, feedback=feedback)
        n = min(max(2, remaining), self.cfg.llm_parallel) if math else 2
        return prompt, n, MATH_GENERATOR_FOCI if math else ()

    def get_generator(self, validator, author, tl):
        manual = os.path.join(self.task.dir, "gen.py")
        if os.path.exists(manual):
            return compile_program(manual, self.build, "gen")
        cached = os.path.join(self.wdir, "gen.py")
        if os.path.exists(cached):
            return compile_program(cached, self.build, "gen")
        if not self.llm:
            return None
        # ENSEMBLE: keep every good generator, not just the best one. Qwen's generators differ a lot from sample to
        # sample (one covers the structure that breaks a solution, another does not); stress then round-robins seeds
        # over all of them (HB_GEN_ENSEMBLE, default 2). See README "Ансамбль генераторов" for the measurement.
        k = max(1, setting("HB_GEN_ENSEMBLE"))  # 2 = what was measured; usually one sample pair
        feedback, best, best_score, good, seen = "", None, -1, [], set()
        for attempt in range(4):
            prompt, n, perspectives = self._generator_query(feedback, k - len(good))
            cands = self._sample_code(prompt, n=n, tag="gen", attempt=attempt, perspectives=perspectives)
            problems = []
            fresh = []
            for code in cands:
                if code not in seen:
                    seen.add(code)
                    fresh.append((f"gen_cand{attempt}_{len(seen)}", code))
            workers = self.cfg.workers if self._math_generators() else 1
            for code, score, probs in self._score_generators(fresh, validator, author, tl, workers):
                problems += probs
                if score > best_score:
                    best, best_score = code, score
                if score >= 0.75:
                    good.append((score, code))
            self.log.event(
                "prep",
                task=self.task.id,
                what="generator",
                attempt=attempt,
                score=round(best_score, 2),
                good=len(good),
                problems=problems[:6],
            )
            if len(good) >= k or (attempt >= 2 and good):
                break
            if problems:
                feedback = "\nYour previous generator had problems:\n" + "\n".join(problems[:6]) + "\nFix them.\n"
            else:  # all fine: ask for a DIFFERENT generator to diversify the ensemble
                feedback = (
                    "\nWrite a generator that is structurally DIFFERENT from a plain uniform random one: other "
                    "distributions, special structures, many equal / extreme values, worst cases.\n"
                )
        if best is None or best_score <= 0:
            return None
        codes = [c for _, c in sorted(good, key=lambda x: -x[0])[:k]] or [best]
        if len(codes) == 1:
            _write_code(cached, codes[0])
            return compile_program(cached, self.build, "gen")
        paths = [_write_code(os.path.join(self.wdir, f"gen_{i}.py"), c) for i, c in enumerate(codes)]
        _write_code(cached, ensemble_dispatcher(paths))
        self.log.event("prep", task=self.task.id, what="generator_ensemble", size=len(paths))
        return compile_program(cached, self.build, "gen")

    def _score_generators(self, candidates, validator, author, tl, workers):
        """Score different generators concurrently, returning results in proposal order."""

        def evaluate(candidate):
            name, code = candidate
            source = _write_code(os.path.join(self.build, name + ".py"), code)
            generator = compile_program(source, os.path.join(self.build, name), "gen")
            score, problems = self.check_generator(generator, validator, author, tl)
            return code, score, problems

        if workers <= 1 or len(candidates) < 2:
            return [evaluate(candidate) for candidate in candidates]
        with ThreadPoolExecutor(min(workers, len(candidates))) as pool:
            return list(pool.map(evaluate, candidates))

    def check_generator(self, gen, validator, author, tl, per_mode=4):
        """Score = share of (mode, seed) runs that produce a valid test the author solves within TL."""
        good, total, problems = 0, 0, []
        for mode in MODES:
            for seed in range(per_mode):
                total += 1
                g = run(gen, b"", tl=10, ml_mb=2048, args=(str(seed), mode))
                if not g.ok or not g.out.strip():
                    problems.append(
                        f"mode={mode} seed={seed}: generator crashed/empty: {g.err.decode(errors='replace')[-300:]}"
                    )
                    continue
                if validator is not None:
                    v = run(validator, g.out, tl=10, ml_mb=2048)
                    if not v.ok:
                        why = v.err.decode(errors="replace")[-200:].strip()
                        problems.append(
                            f"mode={mode} seed={seed}: INVALID test ({why}); test starts with: {g.out[:200]!r}"
                        )
                        continue
                a = run(author, g.out, tl=max(tl * 3, 5), ml_mb=2048)
                if not a.ok:
                    problems.append(
                        f"mode={mode} seed={seed}: author solution {a.status} on this test, the test is probably invalid; "
                        f"starts with {g.out[:200]!r}"
                    )
                    continue
                if a.time > tl * self.cfg.author_slack:
                    problems.append(
                        f"mode={mode} seed={seed}: author needs {a.time:.2f}s > TL {tl}s: test exceeds constraints?"
                    )
                    continue
                good += 1
        return good / max(total, 1), problems

    # ---------------- generation schema for tiny enumeration ----------------
    def tiny_inputs(self):
        """Generate optional small examples from the schema. Regular input validation remains authoritative."""
        if not setting("HB_SCHEMA"):
            return
        try:
            layout = self.get_schema()
        except (BudgetExceeded, OSError, RuntimeError, ValueError) as exc:
            self.log.event("error", task=self.task.id, where="tiny_enum", err=repr(exc))
            return
        if layout:
            yield from schema.enumerate_inputs(layout)

    def get_schema(self):
        """Return the input layout used to construct small cases for the enumerator."""
        cached = Path(self.wdir) / "schema.json"
        if cached.is_file():
            try:
                layout = json.loads(cached.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                self.log.event("error", task=self.task.id, where="schema_cache", err=repr(exc))
            else:
                if schema.well_formed(layout):
                    return layout
        if not self.llm:
            return None
        samples = self.sample_inputs()
        if not samples:
            return None
        feedback = ""
        for attempt in range(2):
            for i in range(2):
                text = self.llm.chat(
                    self.msgs(schema.PROMPT.format(statement=self.statement, feedback=feedback)),
                    temperature=0.2 + 0.3 * i,
                    sample=attempt * 10 + i,
                    max_tokens=3000,
                    tag=f"{self.task.id}:schema",
                )
                sch = extract_json(text)
                if not schema.well_formed(sch):
                    feedback = (
                        '\nYour previous answer was not a well-formed schema JSON with a non-empty "blocks" list.\n'
                    )
                    continue
                bad = [
                    f"sample {k + 1}: {r}"
                    for k, s in enumerate(samples)
                    for r in [schema.check(sch, s.decode(), max_steps=20000)]
                    if r
                ]
                if not bad:
                    cached.write_text(json.dumps(sch, indent=1), encoding="utf-8")
                    self.log.event("prep", task=self.task.id, what="schema", attempt=attempt, ok=True)
                    return sch
                feedback = (
                    "\nYour previous schema REJECTS the statement's own samples (they are valid):\n"
                    + "\n".join(bad[:4])
                    + "\nFix it.\n"
                )
        self.log.event("prep", task=self.task.id, what="schema", ok=False)
        return None

    # ---------------- checker ----------------
    def get_checker(self, author, gen, tl):
        manual = os.path.join(self.task.dir, "checker.py")
        if os.path.isfile(manual):
            return compile_program(manual, self.build, "checker")
        if not self.spec.get("multiple_answers"):
            return None
        cached = os.path.join(self.wdir, "checker.py")
        if os.path.isfile(cached):
            return compile_program(cached, self.build, "checker")
        if not self.llm:
            return None

        cases = self._checker_cases(author, gen, tl)
        codes = self._full_checkers(cases)
        if not codes:
            value = self._value_checker(cases)
            if value is None:
                self.log.event("prep", task=self.task.id, what="checker", ok=False)
                return None
            codes = [value]
        if len(codes) > 1:
            _write_code(os.path.join(self.wdir, "checker_2.py"), codes[1])
        return compile_program(_write_code(cached, codes[0]), self.build, "checker")

    def _checker_cases(self, author, gen, tl):
        """Pair each sample or generated input with its reference output, once for every candidate checker."""
        inputs = self.sample_inputs()
        if gen is not None:
            for seed in range(6):
                result = run(gen, b"", tl=10, ml_mb=2048, args=(str(seed), "small"))
                if result.ok:
                    inputs.append(result.out)
        cases = []
        for inp in inputs:
            result = run(author, inp, tl=max(tl * 3, 5), ml_mb=2048)
            if result.ok:
                cases.append((inp, result.out))
        return cases

    def _probe_checker(self, code, cases, value_only=False):
        """Check reference answers, empty answers and corruptions of each reference answer."""
        candidate = os.path.join(self.build, "checker_cand.py")
        checker = compile_program(_write_code(candidate, code), self.build, "checker")
        errors, missed, probes = [], [], 0
        with tempfile.TemporaryDirectory() as folder:
            inp_file, ans_file, out_file = (Path(folder) / name for name in ("input", "answer", "output"))

            def check(output):
                out_file.write_bytes(output)
                return run(checker, b"", tl=10, ml_mb=2048, args=(str(inp_file), str(out_file), str(ans_file)))

            for inp, answer in cases:
                if value_only and not answer.strip():
                    continue
                inp_file.write_bytes(inp)
                ans_file.write_bytes(answer)
                result = check(answer)
                if not result.ok:
                    errors.append(
                        f"author output REJECTED on input {inp[:150]!r}: {result.err.decode(errors='replace')[-200:]}"
                    )
                if answer.strip() and check(b"").ok:
                    errors.append(f"EMPTY contestant output was ACCEPTED on input {inp[:150]!r}")
                corruptions = perturbed_outputs(answer)
                for why, out in (corruptions[:1] if value_only else corruptions):
                    probes += 1
                    if check(out).ok:
                        missed.append(f"input {inp[:120]!r}: jury answer with {why} was ACCEPTED: {out[:120]!r}")
        return errors, missed, probes

    def _full_checkers(self, cases):
        """Select the strongest full checkers that accept valid answers and reject corrupted outputs."""
        best, best_score, feedback = None, -1.0, ""
        for attempt in range(3):
            accepted = []
            prompt = P.CHECKER.format(statement=self.statement, feedback=feedback)
            for code in self._sample_code(prompt, n=2, tag="checker", attempt=attempt):
                errors, missed, probes = self._probe_checker(code, cases)
                if errors:
                    self.log.event(
                        "prep",
                        task=self.task.id,
                        what="checker_refused",
                        attempt=attempt,
                        reasons=[s[:200] for s in errors[:3]],
                        code_lines=code.count("\n") + 1,
                    )
                    feedback = "\nYour previous checker was wrong:\n" + "\n".join(errors[:5]) + "\n"
                    continue
                rejected = probes - len(missed)
                score = rejected / probes if probes else 1.0
                if score >= 0.75:
                    accepted.append(code)
                    self.log.event(
                        "prep",
                        task=self.task.id,
                        what="checker",
                        attempt=attempt,
                        ok=True,
                        probes=probes,
                        rejected=rejected,
                        n=len(accepted),
                    )
                else:
                    self.log.event(
                        "prep",
                        task=self.task.id,
                        what="checker_lax",
                        attempt=attempt,
                        score=round(score, 2),
                        accepted=[s[:160] for s in missed[:2]],
                    )
                    if score > best_score:
                        best, best_score = code, score
                    feedback = (
                        "\nYour previous checker accepted corrupted answers. Check the value against the "
                        "jury answer and every requirement of the statement:\n" + "\n".join(missed[:4]) + "\n"
                    )
            if accepted:
                return accepted[:2]
        if best is not None:
            self.log.event("prep", task=self.task.id, what="checker", ok=True, lax=True, score=round(best_score, 2))
            return [best]
        return []

    def _value_checker(self, cases):
        """Fall back to the uniquely determined part of an answer, such as an optimum or feasibility."""
        feedback = ""
        for attempt in range(2):
            prompt = P.CHECKER_VALUE.format(statement=self.statement, feedback=feedback)
            for code in self._sample_code(prompt, n=2, tag="checker_value", attempt=attempt):
                errors, missed, probes = self._probe_checker(code, cases, value_only=True)
                if errors:
                    self.log.event(
                        "prep",
                        task=self.task.id,
                        what="checker_value_refused",
                        attempt=attempt,
                        reasons=[s[:200] for s in errors[:3]],
                    )
                    feedback = "\nYour previous checker was wrong:\n" + "\n".join(errors[:5]) + "\n"
                    continue
                self.log.event(
                    "prep",
                    task=self.task.id,
                    what="checker",
                    ok=True,
                    value_only=True,
                    probes=probes,
                    rejected=probes - len(missed),
                )
                self.log.say(f"task {self.task.id}: using a value checker for the unique parts of the answer")
                return code
        return None

    def extra_checkers(self):
        """Independent checkers saved next to checker.py (checker_2.py) -> consensus in the judge."""
        out = []
        p = os.path.join(self.wdir, "checker_2.py")
        if self.spec.get("multiple_answers") and os.path.exists(p):
            out.append(compile_program(p, self.build, "checker_2"))
        return out

    # ---------------- helpers ----------------
    def _schedule_code(self, pool, prompt, n, tag, attempt, perspectives=()):
        if setting("HB_DEADLINE") and tag in ("validator", "checker", "checker_value"):
            # jury run: wall time, not tokens, is the limit -> more parallel samples per round, fewer rounds
            n = max(n, setting("HB_SAMPLES"))

        def one(i):
            design = prompt
            temp_index = i
            if perspectives:
                design += "\nGenerator design focus: " + perspectives[(attempt + i) % len(perspectives)]
                temp_index %= len(perspectives)
            text = self.llm.chat(
                self.msgs(design),
                temperature=0.4 + 0.3 * temp_index,
                sample=attempt * 10 + i,
                tag=f"{self.task.id}:{tag}",
            )
            lang, code = extract_code(text, prefer=("python", "py"))
            return code if lang == "py" else None

        return [pool.submit(one, i) for i in range(n)]

    def _sample_code(self, prompt, n, tag, attempt, perspectives=()):
        if self._proposal_pool is None:
            with ThreadPoolExecutor(max(1, self.cfg.llm_parallel)) as pool:
                jobs = self._schedule_code(pool, prompt, n, tag, attempt, perspectives)
                return [code for job in jobs if (code := job.result())]

        jobs = self._initial_proposals.pop(tag, None) if attempt == 0 else None
        if jobs is None:
            jobs = self._schedule_code(self._proposal_pool, prompt, n, tag, attempt, perspectives)
        return self._read_proposals(jobs, tag)

    def _read_proposals(self, jobs, tag):
        # Any fully tested validator is sufficient. Generators and checkers keep their proposal order so that
        # ensemble ranking, feedback, and independent checker consensus retain the same tie breaking.
        failed = 0
        error = None
        try:
            for job in as_completed(jobs) if tag == "validator" else jobs:
                try:
                    code = job.result()
                except (BudgetExceeded, OSError, RuntimeError) as exc:
                    failed += 1
                    error = exc
                    self.log.event("error", task=self.task.id, where=f"{tag}_proposal", err=repr(exc))
                    continue
                if code:
                    yield code
            if failed == len(jobs) and error is not None:
                raise error
        finally:
            for job in jobs:
                job.cancel()
