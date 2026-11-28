"""Minimal OpenAI-compatible client for the contest Qwen endpoint.

Environment:
    QWEN_API_KEY     team key (or HACK_TOKEN / TEAM_API_KEY); never logged, never passed to children
    QWEN_BASE_URL    default https://hack-contest.hse-hack-club.ru/v1 (with or without /v1)
    QWEN_MODEL       default Qwen/Qwen3-Coder-Next
    LLM_MAX_INPUT    stop calling the model after this many input tokens per process (default 400000)
Every call is appended to work/llm_log.jsonl with its token usage. Answers are cached in
work/llm_cache by a hash of the endpoint and the full request, so reruns cost nothing
(LLM_NO_CACHE=1 forces a fresh call).
"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import time
import urllib.error
import urllib.request

from .tools import WORK

MODEL = os.environ.get("QWEN_MODEL", "Qwen/Qwen3-Coder-Next")
LOG = WORK / "llm_log.jsonl"
CACHE = WORK / "llm_cache"
_used = {"in": 0, "out": 0}


class LLMError(Exception):
    pass


class QuotaError(LLMError):
    """The model quota (hourly or per stage) is exhausted: do not retry, fall back to local work."""


HOURLY_INPUT = int(os.environ.get("LLM_HOURLY_INPUT", "95000"))     # contest: 100k input / hour
HOURLY_OUTPUT = int(os.environ.get("LLM_HOURLY_OUTPUT", "480000"))  # contest: 500k output / hour


def last_hour_usage() -> tuple[int, int]:
    """Input/output tokens spent in the last 60 minutes, from the shared log (all runs)."""
    if not LOG.exists():
        return 0, 0
    cutoff = time.time() - 3600
    ti = to = 0
    for line in LOG.read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(line)
            if "in" not in r:
                continue
            ts = time.mktime(time.strptime(r["time"], "%Y-%m-%d %H:%M:%S"))
        except (ValueError, KeyError):
            continue
        if ts >= cutoff:
            ti += r["in"]
            to += r["out"]
    return ti, to


DEFAULT_BASE_URL = "https://hack-contest.hse-hack-club.ru/v1"
KEY_VARS = ("QWEN_API_KEY", "HACK_TOKEN", "TEAM_API_KEY")


def _key() -> str | None:
    return next((os.environ[k] for k in KEY_VARS if os.environ.get(k)), None)


def available() -> bool:
    return bool(_key())


def _url() -> str:
    base = (os.environ.get("QWEN_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    if not base.endswith("/v1"):
        base += "/v1"
    return base + "/chat/completions"


def _opener():
    """Local servers (llama.cpp, Ollama) are reached directly, bypassing any system proxy."""
    from urllib.parse import urlparse
    host = urlparse(_url()).hostname or ""
    if host in ("localhost", "127.0.0.1", "::1"):
        return urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener()


def usage() -> dict:
    return dict(_used)


def chat(messages: list[dict], tag: str, max_tokens: int = 4000, temperature: float = 0.3) -> str:
    body = json.dumps({"model": MODEL, "messages": messages, "max_tokens": max_tokens,
                       "temperature": temperature}).encode()
    # identical request -> cached answer, no tokens spent (reruns are free)
    key = hashlib.sha256(_url().encode() + b"\0" + body).hexdigest()
    cache_file = CACHE / f"{key}.json"
    if cache_file.exists() and os.environ.get("LLM_NO_CACHE") != "1":
        text = json.loads(cache_file.read_text(encoding="utf-8"))["text"]
        _log({"tag": tag, "cached": True})
        return text
    limit = int(os.environ.get("LLM_MAX_INPUT", "400000"))
    if _used["in"] >= limit:
        raise QuotaError(f"input token budget of this run exhausted ({_used['in']} >= {limit})")
    need = sum(estimate_tokens(m.get("content") or "") for m in messages)
    hi, ho = last_hour_usage()
    if hi + need > HOURLY_INPUT or ho + max_tokens > HOURLY_OUTPUT:
        raise QuotaError(f"hourly budget: {hi} in / {ho} out used in the last hour, this request needs "
                         f"~{need} in / up to {max_tokens} out (limits {HOURLY_INPUT} / {HOURLY_OUTPUT})")
    headers = {"Content-Type": "application/json",
               "Authorization": f"Bearer {_key()}"}
    delay = 5.0
    for attempt in range(6):
        t0 = time.time()
        req = urllib.request.Request(_url(), data=body, headers=headers, method="POST")
        try:
            with _opener().open(req, timeout=float(os.environ.get("LLM_TIMEOUT", "300"))) as resp:
                data = json.loads(resp.read())
            break
        except urllib.error.HTTPError as e:
            msg = e.read()[:300].decode(errors="replace")
            if e.code in (402, 429) and "quota" in msg.lower():
                _log({"tag": tag, "error": e.code, "msg": msg})
                raise QuotaError(f"HTTP {e.code}: server quota exhausted")
            if e.code in (429, 500, 502, 503, 504) and attempt < 5:
                _log({"tag": tag, "error": e.code, "msg": msg})
                time.sleep(delay)
                delay = min(delay * 2, 120)
                continue
            raise LLMError(f"HTTP {e.code}: {msg}")
        except (urllib.error.URLError, TimeoutError, http.client.HTTPException, OSError, ValueError) as e:
            if attempt < 5:
                time.sleep(delay)
                delay = min(delay * 2, 120)
                continue
            raise LLMError(str(e))
    else:
        raise LLMError("no response")
    u = data.get("usage") or {}
    ti, to = int(u.get("prompt_tokens", 0)), int(u.get("completion_tokens", 0))
    _used["in"] += ti
    _used["out"] += to
    text = data["choices"][0]["message"].get("content") or ""
    _log({"tag": tag, "in": ti, "out": to, "sec": round(time.time() - t0, 1),
          "finish": data["choices"][0].get("finish_reason")})
    CACHE.mkdir(parents=True, exist_ok=True)
    cache_file.write_text(json.dumps({"tag": tag, "text": text}, ensure_ascii=False), encoding="utf-8")
    return text


def estimate_tokens(text: str) -> int:
    """Rough upper estimate without the tokenizer: ~3 UTF-8 bytes per token."""
    return len(text.encode("utf-8")) // 3 + 8


def _log(rec: dict):
    WORK.mkdir(exist_ok=True)
    rec["time"] = time.strftime("%Y-%m-%d %H:%M:%S")
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def code_blocks(text: str, lang: str | None = None) -> list[str]:
    """Fenced blocks; lang=None returns all, otherwise those tagged with that language."""
    blocks = []
    for m in re.finditer(r"```([A-Za-z0-9_+-]*)[ \t]*\n(.*?)```", text, re.S):
        tag = m.group(1).lower()
        if lang == "python":
            ok = tag in ("python", "py", "python3")
        elif lang == "text":  # a literal test may come in any non-code fence
            ok = tag in ("", "text", "txt", "plaintext", "plain", "input", "in", "stdin", "console")
        else:
            ok = lang is None or tag == lang
        if ok:
            blocks.append(m.group(2))
    return blocks


def last_python(text: str) -> str | None:
    b = code_blocks(text, "python")
    return b[-1] if b else None
