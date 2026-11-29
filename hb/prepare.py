"""Per-task preparation: spec, validator, generator, checker — each LLM-written and SELF-CHECKED.

Manual override: put gen.py / validator.py / checker.py into the task folder and they are used as-is.
"""
import json
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor

from . import prompts as P
from .execute import compile_program, run
from .compare import same_answer
from .llm import extract_code, extract_json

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
G.permutation(n, rng), G.split_sum(total, parts, rng), G.tree_edges(n, rng, shape), G.connected_graph(n, m, rng),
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
    m = re.search(r"(?:time limit|ограничение по времени|лимит времени|лимиты[^\n:]{0,40}:)[^\d\n]{0,40}(\d+(?:[.,]\d+)?)\s*(мс|ms|с|s|сек|sec|секунд|second)", statement, re.I)
    if m:
        tl = float(m.group(1).replace(",", "."))
        if m.group(2).lower() in ("мс", "ms"):
            tl /= 1000
    m = re.search(r"(?:memory limit|ограничение по памяти|лимит памяти|секунд\w*\s*cpu,)[^\d\n]{0,40}(\d+)\s*(миб|мб|mib|mb|megabytes|мегабайт)", statement, re.I)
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
    tail = statement[m.end():]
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
        ctx = statement[max(prev_end, start - 120):start]
        kind = None
        mi, mo = list(_IN_LABEL.finditer(ctx)), list(_OUT_LABEL.finditer(ctx))
        if mi or mo:   # the label closest to the block wins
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
        res.append(("its first number changed by +1", out[:m.start()] + str(v + 1).encode() + out[m.end():]))
    toks = out.split()
    if len(toks) >= 2:
        cut = out.rstrip()
        res.append(("its last token removed", cut[:cut.rfind(toks[-1])].rstrip() + b"\n"))
    res.append(("an extra line appended", out.rstrip() + b"\n1\n"))
    # a WORD in the middle replaced by another word of the same answer (e.g. a key 'down' -> 'up'): checkers that only
    # compare counts / the first number and never verify the construction itself accept this (seen on task 3)
    words = [m for m in re.finditer(rb"[A-Za-z]+", out)]
    kinds = sorted({m.group() for m in words})
    if len(words) >= 3 and len(kinds) >= 2:
        m = words[len(words) // 2]
        other = next(k for k in kinds if k != m.group())
        res.append(("a middle word replaced by another word", out[:m.start()] + other + out[m.end():]))
    return res


def ensemble_dispatcher(paths):
    """gen.py that forwards `SEED MODE` to one of several generators, round-robin by seed."""
    return ("import sys, runpy, zlib\n"
            f"GENS = {[os.path.abspath(p) for p in paths]!r}\n"
            "a = sys.argv[1] if len(sys.argv) > 1 else '0'\n"
            "i = (int(a) if a.lstrip('-').isdigit() else zlib.crc32(a.encode())) % len(GENS)\n"
            "sys.argv = [GENS[i]] + sys.argv[1:]\n"
            "runpy.run_path(GENS[i], run_name='__main__')\n")


def _write_code(path, code):
    if "genlib" in code and "_GENLIB_DIR" not in code:   # generators may import hb/genlib.py
        code = ("import sys as _s; _GENLIB_DIR = %r; _s.path.insert(0, _GENLIB_DIR)\n"
                % os.path.dirname(os.path.abspath(__file__))) + code
    with open(path, "w", encoding="utf-8") as f:
        f.write(code)
    return path


_GUARANTEE = re.compile(r"гарантир|guarantee|различн|distinct|не пересека|do not (?:intersect|overlap)|не совпада|"
                        r"попарно|pairwise|связн|connected|\btree\b|дерев|перестановк|permutation|"
                        r"сумма[^.]{0,60}не превыша|sum of[^.]{0,60}(?:does not|doesn't) exceed|существует|exists", re.I)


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
        self._probe_lock = threading.Lock()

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
            self.spec = json.load(open(path))
            return self.spec
        spec = {}
        if self.llm:
            for s in range(2):
                spec = extract_json(self.llm.chat(self.msgs(P.SPEC.format(statement=self.statement)),
                                                  temperature=0.2, sample=s, tag=f"{self.task.id}:spec")) or {}
                if isinstance(spec, dict) and spec:
                    break
        if not isinstance(spec, dict):
            spec = {}
        rtl, rml = _regex_limits(self.statement)
        # regex first: it is deterministic, the LLM sometimes misreads limits
        spec["time_limit_sec"] = rtl or spec.get("time_limit_sec") or self.cfg.default_tl
        spec["memory_limit_mb"] = rml or spec.get("memory_limit_mb") or self.cfg.default_ml
        rs = regex_samples(self.statement)
        if rs:   # deterministic parse beats the LLM copy (which may drop newlines/spaces)
            spec["samples"] = rs
        spec.setdefault("samples", [])
        spec.setdefault("multiple_answers", False)
        self.spec = spec
        json.dump(spec, open(path, "w"), ensure_ascii=False, indent=1)
        return spec

    def sample_inputs(self):
        out = []
        for s in self.spec.get("samples") or []:
            if isinstance(s, dict) and s.get("input"):
                out.append(s["input"].strip().encode() + b"\n")
        return out

    # ---------------- validator ----------------
    def get_validators(self, verify=False):
        """Build independent reviewers concurrently. Verification reopens the same accepted slots."""
        slots = {"validator": 0, "validator_2": 5}
        manifest = os.path.join(self.wdir, "validators.json")
        if verify and os.path.isfile(manifest):
            with open(manifest) as f:
                names = json.load(f)
            validators = []
            for name in names:
                program = self.get_validator(name + ".py", slots[name])
                if program is None:
                    raise FileNotFoundError(f"saved validator {name} is missing in {self.wdir}")
                validators.append(program)
            return validators

        dual = int(os.environ.get("HB_VALIDATORS", "1")) >= 2
        if verify:  # old work directories predate the manifest
            dual = dual or os.path.isfile(os.path.join(self.wdir, "validator_2.py"))
        if dual:
            with ThreadPoolExecutor(2) as pool:
                jobs = {name: pool.submit(self.get_validator, name + ".py", offset)
                        for name, offset in slots.items()}
                programs = {}
                for name, job in jobs.items():
                    try:
                        programs[name] = job.result()
                    except Exception as e:
                        self.log.event("error", task=self.task.id, where=name, err=repr(e))
        else:
            programs = {"validator": self.get_validator()}
        accepted = {}
        sources = set()
        for name, program in programs.items():
            if program is None:
                continue
            with open(program.src, "rb") as f:
                source = f.read()
            if source not in sources:
                accepted[name] = program
                sources.add(source)
        if not verify:
            tmp = manifest + ".tmp"
            with open(tmp, "w") as f:
                json.dump(list(accepted), f)
            os.replace(tmp, manifest)
        return list(accepted.values())

    def get_validator(self, name="validator.py", offset=0):
        """offset > 0: an independent second validator (other samples of the model), saved under `name`."""
        slot = name[:-3]
        build = os.path.join(self.build, slot)
        os.makedirs(build, exist_ok=True)
        manual = os.path.join(self.task.dir, "validator.py")
        if offset == 0 and os.path.exists(manual):
            return compile_program(manual, build, slot)
        cached = os.path.join(self.wdir, name)
        if os.path.exists(cached):
            return compile_program(cached, build, slot)
        if not self.llm:
            return None
        samples = self.sample_inputs()
        negatives = negative_probes(samples)
        if os.environ.get("HB_GUARANTEE_PROBES", "1") != "0":   # measured: 9/18 invalid caught vs 6/18, 1/22 valid lost
            with self._probe_lock:
                negatives = negatives + self.guarantee_violations()
        perspective = ""
        if offset:
            perspective = ("\nWork independently as the mathematical constraints reviewer. Derive the input grammar "
                           "from the original statement. Check cardinalities, inclusive boundary cases, and relations "
                           "between fields. Distinguish input constraints from conditions required of the answer.\n")
        feedback, fallback = "", None
        for attempt in range(3):
            cands = self._sample_code(P.VALIDATOR.format(statement=self.statement, constraints=self.constraints,
                                                         guarantees=statement_guarantees(self.statement),
                                                         feedback=perspective + feedback), n=2, tag=slot, attempt=attempt + offset)
            problems, lax = [], []
            for code in cands:
                p = compile_program(_write_code(os.path.join(build, "candidate.py"), code), build, slot)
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
                accepted = [f"{why}, was ACCEPTED but it is malformed:\n{inp.decode(errors='replace')[:300]!r}"
                            for why, inp in negatives if run(p, inp, tl=10, ml_mb=2048).ok]
                if not accepted:
                    _write_code(cached, code)
                    self.log.event("prep", task=self.task.id, what=slot, attempt=attempt, ok=True,
                                   negatives=len(negatives))
                    return compile_program(cached, build, slot)
                fallback = fallback or code
                lax.extend(accepted)
            if fallback and attempt >= 1:
                break
            feedback = ("\nYour previous validator was wrong:\n" + "\n".join((problems + lax)[:6]) +
                        "\nFix it (check the exact number of tokens / lines the format requires).\n")
            self.log.event("prep", task=self.task.id, what=slot, attempt=attempt, ok=False,
                           problems=(problems + lax)[:6])
        if fallback:
            _write_code(cached, fallback)
            self.log.event("prep", task=self.task.id, what=slot, ok=True, lax=True)
            return compile_program(cached, build, slot)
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
            text = self.llm.chat(self.msgs(P.GUARANTEE_VIOLATIONS.format(statement=self.statement, guarantees=g)),
                                 temperature=0.3, tag=f"{self.task.id}:gviol")
        except Exception as e:
            self.log.event("error", task=self.task.id, where="gviol", err=repr(e))
            return self._gviol
        fence = chr(96) * 3
        for m in re.finditer(r"###\s*violates:\s*(.+?)\n\s*" + fence + r"[a-z]*\n(.*?)" + fence, text, re.S):
            inp = m.group(2).strip()
            if inp and len(inp) < 5000:
                self._gviol.append((f"input that violates the guarantee '{m.group(1).strip()[:150]}'",
                                    inp.encode() + b"\n"))
        self.log.event("prep", task=self.task.id, what="guarantee_violations", n=len(self._gviol))
        return self._gviol

    # ---------------- generator ----------------
    def get_generator(self, validator, author, tl, extra_validators=()):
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
        k = max(1, int(os.environ.get("HB_GEN_ENSEMBLE", 2)))   # 2 = what was measured; usually one sample pair
        math_review = "math_review" in {role.strip() for role in self.cfg.roles.split(",")}
        prompt = MATH_GENERATOR if math_review else P.GENERATOR
        feedback, best, best_score, good, seen = "", None, -1, [], set()
        for attempt in range(4):
            n = min(max(2, k - len(good)), self.cfg.llm_parallel) if math_review else 2
            cands = self._sample_code(prompt.format(statement=self.statement, constraints=self.constraints,
                                                    feedback=feedback), n=n, tag="gen", attempt=attempt,
                                      perspectives=MATH_GENERATOR_FOCI if math_review else ())
            problems = []
            for code in cands:
                if code in seen:
                    continue
                seen.add(code)
                p = compile_program(_write_code(os.path.join(self.build, f"gen_cand{attempt}_{len(seen)}.py"), code),
                                    self.build, "gen")
                score, probs = self.check_generator(p, validator, author, tl, extra_validators=extra_validators)
                problems += probs
                if score > best_score:
                    best, best_score = code, score
                if score >= 0.75:
                    good.append((score, code))
            self.log.event("prep", task=self.task.id, what="generator", attempt=attempt, score=round(best_score, 2),
                           good=len(good), problems=problems[:6])
            if len(good) >= k or (attempt >= 2 and good):
                break
            if problems:
                feedback = "\nYour previous generator had problems:\n" + "\n".join(problems[:6]) + "\nFix them.\n"
            else:   # all fine: ask for a DIFFERENT generator to diversify the ensemble
                feedback = ("\nWrite a generator that is structurally DIFFERENT from a plain uniform random one: other "
                            "distributions, special structures, many equal / extreme values, worst cases.\n")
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

    def check_generator(self, gen, validator, author, tl, per_mode=4, extra_validators=()):
        """Score = share of (mode, seed) runs that produce a valid test the author solves within TL."""
        good, total, problems = 0, 0, []
        validators = ([validator] if validator is not None else []) + list(extra_validators)
        for mode in MODES:
            for seed in range(per_mode):
                total += 1
                g = run(gen, b"", tl=10, ml_mb=2048, args=(str(seed), mode))
                if not g.ok or not g.out.strip():
                    problems.append(f"mode={mode} seed={seed}: generator crashed/empty: {g.err.decode(errors='replace')[-300:]}")
                    continue
                rejection = None
                for reviewer in validators:
                    v = run(reviewer, g.out, tl=10, ml_mb=2048)
                    if not v.ok:
                        rejection = f"{reviewer.name}: {v.err.decode(errors='replace')[-200:].strip()}"
                        break
                if rejection is not None:
                    problems.append(f"mode={mode} seed={seed}: INVALID test ({rejection}); "
                                    f"test starts with: {g.out[:200]!r}")
                    continue
                a = run(author, g.out, tl=max(tl * 3, 5), ml_mb=2048)
                if not a.ok:
                    problems.append(f"mode={mode} seed={seed}: author solution {a.status} on this test, the test is probably invalid; "
                                    f"starts with {g.out[:200]!r}")
                    continue
                if a.time > tl * self.cfg.author_slack:
                    problems.append(f"mode={mode} seed={seed}: author needs {a.time:.2f}s > TL {tl}s: test exceeds constraints?")
                    continue
                good += 1
        return good / max(total, 1), problems

    # ---------------- declarative input schema (deterministic second validator) ----------------
    def get_schema(self):
        """The model extracts a formal schema (counts, bounds, nested test cases, sums); deterministic code checks
        it. Kept only if every trusted sample matches it. Returns the schema dict or None."""
        from . import schema as S
        cached = os.path.join(self.wdir, "schema.json")
        if os.path.exists(cached):
            try:
                return json.load(open(cached))
            except Exception:
                return None
        if not self.llm or os.environ.get("HB_SCHEMA", "0") != "1":
            return None
        samples = self.sample_inputs()
        if not samples:
            return None
        feedback = ""
        for attempt in range(2):
            for i in range(2):
                text = self.llm.chat(self.msgs(S.PROMPT.format(statement=self.statement, feedback=feedback)),
                                     temperature=0.2 + 0.3 * i, sample=attempt * 10 + i, max_tokens=3000,
                                     tag=f"{self.task.id}:schema")
                sch = extract_json(text)
                if not S.well_formed(sch):
                    feedback = "\nYour previous answer was not a well-formed schema JSON with a non-empty \"blocks\" list.\n"
                    continue
                bad = [f"sample {k + 1}: {r}" for k, s in enumerate(samples) for r in [S.check(sch, s.decode())] if r]
                if not bad:
                    json.dump(sch, open(cached, "w"), indent=1)
                    self.log.event("prep", task=self.task.id, what="schema", attempt=attempt, ok=True)
                    return sch
                feedback = ("\nYour previous schema REJECTS the statement's own samples (they are valid):\n" +
                            "\n".join(bad[:4]) + "\nFix it.\n")
        self.log.event("prep", task=self.task.id, what="schema", ok=False)
        return None

    # ---------------- naive solution (independent second judge) ----------------
    NAIVE = """Write a SIMPLE, OBVIOUSLY CORRECT brute-force solution of this competitive programming problem.

=== STATEMENT ===
{statement}
=== END ===

Requirements:
- Python 3, reads stdin, prints the answer exactly in the required output format.
- Correctness matters, speed does NOT: use exhaustive search / direct simulation / the most literal reading of the
  statement. It only has to work on small inputs. Do not copy any clever algorithm.
- Do not validate the input, assume it is correct.
{feedback}Give the code in one ```python block."""

    def get_naive(self, author, tl):
        """Independent brute-force solution written by the model. Used only to VETO suspicious hacks: if it finishes
        and disagrees with the author, the input probably violates a guarantee the validator missed."""
        cached = os.path.join(self.wdir, "naive.py")
        if os.path.exists(cached):
            return compile_program(cached, self.build, "naive")
        if not self.llm or os.environ.get("HB_NAIVE", "0") != "1" or self.spec.get("multiple_answers"):
            return None
        samples = [s for s in self.spec.get("samples") or [] if isinstance(s, dict) and s.get("input") and s.get("output")]
        if not samples:
            return None
        feedback = ""
        for attempt in range(2):
            for code in self._sample_code(self.NAIVE.format(statement=self.statement, feedback=feedback), n=2,
                                          tag="naive", attempt=attempt):
                p = compile_program(_write_code(os.path.join(self.build, "naive_cand.py"), code), self.build, "naive")
                bad = []
                for s in samples:
                    r = run(p, s["input"].strip().encode() + b"\n", tl=20, ml_mb=2048)
                    if not r.ok or not same_answer(s["output"].encode(), r.out):
                        bad.append(f"on sample {s['input'][:100]!r} expected {s['output'][:60]!r}, got "
                                   f"{(r.out.decode(errors='replace') if r.ok else r.status)[:60]!r}")
                if not bad:
                    _write_code(cached, code)
                    self.log.event("prep", task=self.task.id, what="naive", attempt=attempt, ok=True)
                    return compile_program(cached, self.build, "naive")
                feedback = "\nYour previous solution was wrong:\n" + "\n".join(bad[:4]) + "\n"
        self.log.event("prep", task=self.task.id, what="naive", ok=False)
        return None

    # ---------------- checker ----------------
    def get_checker(self, author, gen, tl):
        manual = os.path.join(self.task.dir, "checker.py")
        if os.path.exists(manual):
            return compile_program(manual, self.build, "checker")
        if not self.spec.get("multiple_answers"):
            return None
        cached = os.path.join(self.wdir, "checker.py")
        if os.path.exists(cached):
            return compile_program(cached, self.build, "checker")
        if not self.llm:
            return None
        tests = self.sample_inputs()
        if gen is not None:
            for seed in range(6):
                g = run(gen, b"", tl=10, ml_mb=2048, args=(str(seed), "small"))
                if g.ok:
                    tests.append(g.out)
        feedback, best, best_score, accepted = "", None, -1.0, []
        for attempt in range(3):
            if accepted:   # both samples of an attempt are checked; no extra request just for a second checker
                break
            for code in self._sample_code(P.CHECKER.format(statement=self.statement, feedback=feedback), n=2,
                                          tag="checker", attempt=attempt):
                p = compile_program(_write_code(os.path.join(self.build, "checker_cand.py"), code), self.build, "checker")
                bad, lax, probes, rejected = [], [], 0, 0
                for t in tests:
                    a = run(author, t, tl=max(tl * 3, 5), ml_mb=2048)
                    if not a.ok:
                        continue
                    import tempfile
                    with tempfile.TemporaryDirectory() as d:
                        fi, fo, fe = os.path.join(d, "in"), os.path.join(d, "ans"), os.path.join(d, "empty")
                        open(fi, "wb").write(t)
                        open(fo, "wb").write(a.out)
                        open(fe, "wb").write(b"")
                        r = run(p, b"", tl=10, ml_mb=2048, args=(fi, fo, fo))
                        if not r.ok:
                            bad.append(f"author output REJECTED on input {t[:150]!r}: {r.err.decode(errors='replace')[-200:]}")
                        if a.out.strip() and run(p, b"", tl=10, ml_mb=2048, args=(fi, fe, fo)).ok:
                            bad.append(f"EMPTY contestant output was ACCEPTED on input {t[:150]!r}")
                        # negative probes (generalised from the claude-baseline branch's validator probes): slightly
                        # corrupted jury answers must be rejected, otherwise WA hacks are silently missed
                        for why, out in perturbed_outputs(a.out):
                            fp = os.path.join(d, "pert")
                            open(fp, "wb").write(out)
                            probes += 1
                            if run(p, b"", tl=10, ml_mb=2048, args=(fi, fp, fo)).ok:
                                lax.append(f"input {t[:120]!r}: jury answer with {why} was ACCEPTED: {out[:120]!r}")
                            else:
                                rejected += 1
                if bad:
                    self.log.event("prep", task=self.task.id, what="checker_refused", attempt=attempt,
                                   reasons=[b[:200] for b in bad[:3]], code_lines=code.count("\n") + 1)
                    feedback = "\nYour previous checker was wrong:\n" + "\n".join(bad[:5]) + "\n"
                    continue
                score = rejected / probes if probes else 1.0
                if score >= 0.75:
                    accepted.append(code)
                    self.log.event("prep", task=self.task.id, what="checker", attempt=attempt, ok=True,
                                   probes=probes, rejected=rejected, n=len(accepted))
                    continue
                self.log.event("prep", task=self.task.id, what="checker_lax", attempt=attempt,
                               score=round(score, 2), accepted=[x[:160] for x in lax[:2]])
                if score > best_score:
                    best, best_score = code, score
                feedback = ("\nYour previous checker is too LENIENT: it accepted corrupted answers. Check the value of "
                            "the answer against the jury answer and every requirement of the statement:\n"
                            + "\n".join(lax[:4]) + "\n")
        if accepted:
            _write_code(cached, accepted[0])
            for i, code in enumerate(accepted[1:2], 2):
                _write_code(os.path.join(self.wdir, f"checker_{i}.py"), code)
            return compile_program(cached, self.build, "checker")
        if best is not None:
            _write_code(cached, best)
            self.log.event("prep", task=self.task.id, what="checker", ok=True, lax=True, score=round(best_score, 2))
            return compile_program(cached, self.build, "checker")
        vc = self._value_checker(author, tests, tl)
        if vc is not None:
            return vc
        self.log.event("prep", task=self.task.id, what="checker", ok=False)
        return None

    def _value_checker(self, author, tests, tl):
        """No full checker passed: compare only the uniquely determined part of the answer (YES/NO, optimum)."""
        import tempfile
        feedback = ""
        for attempt in range(2):
            for code in self._sample_code(P.CHECKER_VALUE.format(statement=self.statement, feedback=feedback), n=2,
                                          tag="checker_value", attempt=attempt):
                p = compile_program(_write_code(os.path.join(self.build, "checker_cand.py"), code), self.build, "checker")
                bad, wrong_value, probes = [], 0, 0
                for t in tests:
                    a = run(author, t, tl=max(tl * 3, 5), ml_mb=2048)
                    if not a.ok or not a.out.strip():
                        continue
                    with tempfile.TemporaryDirectory() as d:
                        fi, fo, fe, fp = (os.path.join(d, x) for x in ("in", "ans", "empty", "pert"))
                        open(fi, "wb").write(t); open(fo, "wb").write(a.out); open(fe, "wb").write(b"")
                        r = run(p, b"", tl=10, ml_mb=2048, args=(fi, fo, fo))
                        if not r.ok:
                            bad.append(f"author output REJECTED on input {t[:150]!r}: {r.err.decode(errors='replace')[-200:]}")
                        if run(p, b"", tl=10, ml_mb=2048, args=(fi, fe, fo)).ok:
                            bad.append(f"EMPTY contestant output was ACCEPTED on input {t[:150]!r}")
                        # the first number of the answer changed: a value checker must notice it
                        for why, out in perturbed_outputs(a.out)[:1]:
                            open(fp, "wb").write(out)
                            probes += 1
                            wrong_value += not run(p, b"", tl=10, ml_mb=2048, args=(fi, fp, fo)).ok
                if bad:
                    self.log.event("prep", task=self.task.id, what="checker_value_refused", attempt=attempt,
                                   reasons=[b[:200] for b in bad[:3]])
                    feedback = "\nYour previous checker was wrong:\n" + "\n".join(bad[:5]) + "\n"
                    continue
                cached = os.path.join(self.wdir, "checker.py")
                _write_code(cached, code)
                self.log.event("prep", task=self.task.id, what="checker", ok=True, value_only=True,
                               probes=probes, rejected=wrong_value)
                self.log.say(f"task {self.task.id}: no full checker passed -> VALUE checker (unique parts of the answer)")
                return compile_program(cached, self.build, "checker")
        return None

    def extra_checkers(self):
        """Independent checkers saved next to checker.py (checker_2.py) -> consensus in the judge."""
        out = []
        p = os.path.join(self.wdir, "checker_2.py")
        if self.spec.get("multiple_answers") and os.path.exists(p):
            out.append(compile_program(p, self.build, "checker_2"))
        return out

    # ---------------- helpers ----------------
    def _sample_code(self, prompt, n, tag, attempt, perspectives=()):
        if os.environ.get("HB_DEADLINE") and tag in ("validator", "validator_2", "checker", "checker_value"):
            # jury run: wall time, not tokens, is the limit -> more parallel samples per round, fewer rounds
            n = max(n, int(os.environ.get("HB_SAMPLES", 3)))
        def one(i):
            design = prompt
            temp_index = i
            if perspectives:
                design += "\nGenerator design focus: " + perspectives[(attempt + i) % len(perspectives)]
                temp_index %= len(perspectives)
            text = self.llm.chat(self.msgs(design), temperature=0.4 + 0.3 * temp_index, sample=attempt * 10 + i,
                                 tag=f"{self.task.id}:{tag}")
            lang, code = extract_code(text, prefer=("python", "py"))
            return code if lang == "py" else None
        with ThreadPoolExecutor(n) as ex:
            return [c for c in ex.map(one, range(n)) if c]
