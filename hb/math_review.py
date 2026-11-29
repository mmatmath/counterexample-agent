"""Independent Qwen proposals and peer review for algorithmic contest test data."""
import concurrent.futures
import hashlib
import json
import random

from .llm import BudgetExceeded, extract_json


PERSPECTIVES = (
    "Derive the algorithm's invariant and find a legal instance where its claimed answer is mathematically wrong.",
    "Construct structured families of valid examples. Compare extremal configurations with the algorithm's shortcuts.",
    "Act as the independent algorithmic complexity reviewer. Derive asymptotic bounds for both algorithms. "
    "Construct at least two LARGE legal workload families, using concise repetition or seeded distributions. "
    "Vary size and structure, and use the measured CPU results. Avoid repeating tiny correctness examples.",
)
FORMAT = """Return one JSON object with 'reason' (a brief mathematical derivation) and 'inputs' (up to four tests).
A test is a list of consecutive literal text fragments. For long inputs a fragment can instead be
{"text":"1 3 ","repeat":5000} or {"start":1,"step":1,"count":5000,"sep":" "}.
For a reproducible uniform integer sequence use {"low":0,"high":50,"count":1000,"seed":9,"sep":" "}.\nFor a reproducible sequence from a finite set use {"choices":[3,5,8],"count":1000,"seed":9}.\nFor example the test ["4\\n",{"text":"7 ","repeat":3},"8\\n"] expands to two lines.
Supply all required sizes and separators. Return data only. Use exclusively the legal input grammar,
algorithmic correctness and ordinary complexity from the contest statement."""
SYSTEM = "You are a competitive programming mathematician. All claims are checked by the problem's local judge."


def expand(parts, limit):
    """Expand a bounded, data-only input recipe into the literal bytes given to the local judge."""
    if not isinstance(parts, list) or not 0 < len(parts) <= 256 or limit < 1:
        raise ValueError("a test must be a nonempty list of at most 256 fragments")
    data = bytearray()

    def append(value, copies=1):
        if type(copies) is not int or copies < 0 or len(value) * copies > limit - len(data):
            raise ValueError("invalid repeat count or input exceeds size limit")
        if value and copies:
            data.extend(value * copies)

    for part in parts:
        if isinstance(part, str):
            append(part.encode())
        elif isinstance(part, dict) and set(part) == {"text", "repeat"} and isinstance(part["text"], str):
            append(part["text"].encode(), part["repeat"])
        elif isinstance(part, dict):
            count, sep = part.get("count"), part.get("sep", " ")
            if type(count) is not int or not 0 <= count <= limit - len(data) or not isinstance(sep, str) or len(sep) > 16:
                raise ValueError("invalid sequence length or separator")
            keys = set(part) - {"sep"}
            if keys == {"start", "step", "count"} and all(type(part[k]) is int for k in ("start", "step")):
                values = (part["start"] + i * part["step"] for i in range(count))
            elif keys == {"low", "high", "count", "seed"} and all(type(part[k]) is int for k in ("low", "high", "seed")):
                rng = random.Random(part["seed"])
                if part["low"] > part["high"]:
                    raise ValueError("reversed numeric bounds")
                values = (rng.randint(part["low"], part["high"]) for _ in range(count))
            elif (keys == {"choices", "count", "seed"} and type(part["seed"]) is int and isinstance(part["choices"], list)
                  and 0 < len(part["choices"]) <= 256 and all(type(x) is int for x in part["choices"])):
                rng = random.Random(part["seed"])
                values = (rng.choice(part["choices"]) for _ in range(count))
            else:
                raise ValueError("unknown sequence format")
            sep = sep.encode()
            for i, value in enumerate(values):
                if i:
                    append(sep)
                append(str(value).encode())
        else:
            raise ValueError("unknown input fragment")
    if not data.strip():
        raise ValueError("empty test")
    if not data.endswith(b"\n"):
        append(b"\n")
    return bytes(data)


def math_review(roles, sol):
    h = roles.h
    ctx = roles._ctx(sol, with_author=True)
    key = h.key(sol)
    seen = {}

    def ask(lane, stage, brief, wave):
        other = (lane + 1) % len(PERSPECTIVES) if stage == "review" else lane
        focus = PERSPECTIVES[other]
        instruction = ("Independently examine the reasoning and measured results below from another researcher. "
                       "Recalculate the alleged difference by hand on the smallest proposed example. If execution "
                       "refuted the prediction, explicitly discard the refuted explanation. Check the input "
                       "grammar, all counts, and the mathematical identities used. Construct a new family. "
                       "When observations suggest equal answers, also examine algorithmic running time at scale." if stage == "review" else "Work independently to propose new tests.")
        prompt = "\n\n".join((ctx, instruction, focus, brief, FORMAT))
        text = h.llm.chat([{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}],
                          sample=1000 * h.cfg.seed + 10 * wave + lane, temperature=0.65, max_tokens=3500, tag=f"{key}:math_review:{stage}")
        result = extract_json(text)
        if not isinstance(result, dict) or not isinstance(result.get("inputs"), list):
            return {"reason": "Malformed response. Return a complete JSON object.", "inputs": []}
        return result

    def evaluate(result, stage):
        reports = []
        for parts in result["inputs"][:4]:
            if sol not in h.alive:
                break
            try:
                inp = expand(parts, h.judge.max_input_bytes)
            except (ValueError, OverflowError) as exc:
                reports.append(f"malformed test: {exc}")
                continue
            fingerprint = hashlib.sha256(inp).digest()
            if fingerprint in seen:
                reports.append("previous run: " + seen[fingerprint])
                continue
            valid, why = h.judge.validate(inp)
            if not valid:
                seen[fingerprint] = "input rejected by validator: " + str(why)[-200:]
                reports.append(seen[fingerprint])
                continue
            verdict, evidence = h.judge.confirm(sol, inp, observations=True)
            seen[fingerprint] = f"{len(inp)} bytes: {verdict or 'no confirmed difference'} ({evidence})"
            reports.append(seen[fingerprint])
            if verdict in ("WA", "TLE"):
                h.record(sol, inp, verdict, f"math_{stage}", evidence)
        # Keep the construction as well as the measurements: a reviewer can then correct misplaced values.
        brief = {"reason": str(result.get("reason", ""))[:1400], "recipes": result["inputs"][:4], "runs": reports}
        return json.dumps(brief, ensure_ascii=False)[:5000]

    lanes = len(PERSPECTIVES)
    history = [""] * lanes
    for wave in range(h.cfg.llm_rounds):
        if sol not in h.alive:
            break
        with concurrent.futures.ThreadPoolExecutor(min(lanes, max(1, h.cfg.llm_parallel))) as pool:
            # Tell each lane what the others have already tried, so a new wave can pursue a different family.
            summaries = [f"Lane {i + 1}: {note[-1100:]}" for i, note in enumerate(history) if note]
            shared = "\nOther measured hypotheses from the previous wave:\n" + "\n".join(summaries) if summaries else ""
            pending = {pool.submit(ask, i, "propose", history[i] + shared, wave): (i, "propose") for i in range(lanes)}
            while pending:
                done, _ = concurrent.futures.wait(pending, return_when=concurrent.futures.FIRST_COMPLETED)
                for future in done:
                    lane, stage = pending.pop(future)
                    if sol not in h.alive:
                        for f in pending:
                            f.cancel()
                        continue
                    try:
                        result = future.result()
                    except BudgetExceeded:
                        for f in pending:
                            f.cancel()
                        raise
                    except Exception as exc:
                        h.log.event("error", task=h.task.id, sol=sol, where=f"math_{stage}", err=repr(exc))
                        continue
                    brief = evaluate(result, stage)
                    h.log.event("math_review", task=h.task.id, sol=sol, lane=lane, wave=wave, stage=stage,
                                proposals=len(result["inputs"][:4]), solved=sol not in h.alive)
                    if stage == "propose" and sol in h.alive:
                        history[lane] = brief
                        pending[pool.submit(ask, lane, "review", brief, wave)] = (lane, "review")
                    elif stage == "review":
                        history[lane] = (history[lane][:1700] + "\nPeer review and measurements:\n" + brief)[:6400]
    return sol not in h.alive
