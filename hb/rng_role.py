"""Check mathematical RNG hypotheses on valid inputs and measure fresh-process outcomes."""

import hashlib
import json
import time
from pathlib import Path

from .config import setting
from .llm import extract_json
from .math_families import input_generator
from .math_review import expand
from .prompts import RNG_REVIEW
from .rng_cpp import scan_cpp
from .rng_python import scan_python


def _measure(h, sol, data, requested, deadline):
    judge = h.judge
    histogram = dict.fromkeys(("OK", "WA", "RE", "TLE", "MLE"), 0)
    cpu = []
    evidence = ""
    valid, why = judge.validate(data)
    if not valid:
        status, evidence = "invalid", why
    elif time.time() >= deadline or sol not in h.alive:
        status = "incomplete"
    else:
        author, raw = judge.author_ok(data)
        if author is None:
            status, evidence = "reference_rejected", raw.status
        else:
            for _ in range(requested):
                if time.time() >= deadline or sol not in h.alive:
                    break
                verdict, result = judge.verdict(sol, data, author)
                histogram[verdict or "OK"] += 1
                cpu.append(round(result.time, 4))
            observed = [name for name, count in histogram.items() if count]
            if len(cpu) < requested or time.time() >= deadline or sol not in h.alive:
                status = "incomplete"
            elif len(observed) > 1:
                status = "unstable"
            elif observed == ["OK"]:
                status = "passed"
            else:
                verdict, evidence = judge.confirm(sol, data)
                status = "unconfirmed"
                if verdict == observed[0] and time.time() < deadline:
                    if h.record(sol, data, verdict, "rng", evidence):
                        status = "reproduced"
    result = dict(
        status=status,
        repeats=len(cpu),
        requested_repeats=requested,
        histogram=histogram,
        cpu_seconds=cpu,
        evidence=evidence,
    )
    h.log.event(
        "rng_trials", task=h.task.id, sol=sol, size=len(data), sha256=hashlib.sha256(data).hexdigest(), **result
    )
    return result


def _candidates(roles, sol, reply, round_no, limit, deadline):
    inputs = reply.get("inputs")
    for i, parts in enumerate(inputs[:4] if isinstance(inputs, list) else []):
        if time.time() >= deadline:
            return
        try:
            yield f"input {i + 1}", expand([parts] if isinstance(parts, str) else parts, limit)
        except (ValueError, OverflowError):
            continue
    code = reply.get("generator")
    if not isinstance(code, str) or not code.strip() or time.time() >= deadline:
        return
    with input_generator(code, roles.dir, f"rng_{sol}_") as generate:
        if generate is None:
            return
        for scale in (0, 2, 3, 1):
            remaining = deadline - time.time()
            if remaining <= 0 or sol not in roles.h.alive:
                return
            seed = roles.h.cfg.seed + round_no
            data = generate(seed, scale, limit, remaining)
            if data:
                yield f"generator seed={seed} scale={scale}", data


def run_rng(roles, sol):
    h = roles.h
    program = h.judge.wrongs[sol]
    scanner = {"py": scan_python, "cpp": scan_cpp, "c": scan_cpp}.get(program.lang)
    findings = scanner(Path(program.src).read_text(encoding="utf-8", errors="replace")) if scanner else []
    h.log.event("rng_scan", task=h.task.id, sol=sol, findings=findings)
    if not any(f["kind"] in {"draw", "wrapper"} for f in findings) or not h.llm or h.cfg.targeted_seconds <= 0:
        return False
    deadline = setting("HB_DEADLINE") or float("inf")
    key = h.key(sol)
    repeats = max(2, setting("HB_RNG_REPEATS"))
    ctx = roles._ctx(sol, with_author=True)
    prompt = "\n\n".join(
        (ctx, "Static RNG observations:\n" + json.dumps(findings[:60], ensure_ascii=False), RNG_REVIEW)
    )
    feedback = ""
    seen = set()
    for round_no in range(h.cfg.llm_rounds):
        if (
            sol not in h.alive
            or time.time() >= deadline
            or h.cfg.token_limit_reached(h.llm.used(key), h.cfg.sol_tokens)
        ):
            break
        raw = h.llm.chat(
            [{"role": "user", "content": prompt + feedback}],
            sample=h.cfg.seed + round_no,
            temperature=0.65,
            max_tokens=3500,
            tag=f"{key}:rng",
        )
        reply = extract_json(raw)
        if not isinstance(reply, dict):
            feedback = "\nReturn one JSON object with the requested fields."
            continue
        hypothesis = str(reply.get("hypothesis", ""))[:1200]
        h.log.event("rng_hypothesis", task=h.task.id, sol=sol, round=round_no, hypothesis=hypothesis)
        observations = []
        until = min(deadline, time.time() + h.cfg.targeted_seconds)
        for label, data in _candidates(roles, sol, reply, round_no, h.judge.max_input_bytes, until):
            if sol not in h.alive or time.time() >= until:
                break
            digest = hashlib.sha256(data).digest()
            if digest in seen:
                observations.append(f"{label}: identical input already measured")
                continue
            seen.add(digest)
            result = _measure(h, sol, data, repeats, deadline)
            if result["status"] == "reproduced":
                return True
            observations.append(f"{label}, {len(data)} bytes: " + json.dumps(result, ensure_ascii=False))
        if not observations and not reply.get("inputs") and not reply.get("generator"):
            break
        previous = json.dumps(
            {"hypothesis": hypothesis, "inputs": reply.get("inputs"), "generator": reply.get("generator")},
            ensure_ascii=False,
        )
        feedback = "\nPrevious proposal:\n" + previous[:3000] + "\nMeasured results:\n" + "\n".join(observations)[:4000]
    return False
