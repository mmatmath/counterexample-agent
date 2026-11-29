"""OpenAI-compatible chat client with caching, deadlines and rolling input-token quotas."""
import hashlib
import http.client
import json
import os
import random
import re
import tempfile
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from email.utils import parsedate_to_datetime

from .config import setting
from .quota import HourlyQuota
from .role_names import MATH_ROLES


class BudgetExceeded(Exception):
    pass


def _deadline_left():
    deadline = setting("HB_DEADLINE")
    return deadline - time.time() if deadline else None


def _check_deadline():
    left = _deadline_left()
    if left is not None and left <= 45:
        raise BudgetExceeded("the run's time budget is over (HB_DEADLINE)")


def _req_timeout():
    timeout = setting("HB_LLM_TIMEOUT")
    left = _deadline_left()
    return min(timeout, max(1, left - 30)) if left is not None else timeout


def _sleep(seconds):
    _check_deadline()
    left = _deadline_left()
    if left is not None:
        seconds = min(seconds, max(0.0, left - 45))
    time.sleep(max(0.0, seconds))
    _check_deadline()


def _retry_after(headers):
    raw = headers.get("Retry-After") if headers else None
    if not raw:
        return None
    try:
        return max(0, float(raw))
    except ValueError:
        try:
            return max(0, parsedate_to_datetime(raw).timestamp() - time.time())
        except (TypeError, ValueError, OverflowError):
            return None


def _read_stream(response):
    """Read SSE events incrementally so timeouts and usage reflect the stream."""
    pieces, usage = [], {}
    try:
        for raw in response:
            left = _deadline_left()
            if left is not None and left < 20:
                raise BudgetExceeded("the run's time budget is over during a streamed answer")
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                event = json.loads(data)
            except json.JSONDecodeError:
                continue
            if event.get("error"):
                raise ConnectionError(f"stream error: {str(event['error'])[:200]}")
            for choice in event.get("choices") or []:
                content = (choice.get("delta") or {}).get("content")
                if content:
                    pieces.append(content)
            if event.get("usage"):
                usage = event["usage"]
    except (OSError, http.client.IncompleteRead) as err:
        complete = "".join(pieces)
        if re.search(r"`{3}[\w+]*\n.*?`{3}", complete, re.S):
            return complete, usage
        raise ConnectionError(f"stream broken: {err}") from err
    return "".join(pieces), usage


class LLM:
    _no_stream = False

    def __init__(self, cfg, log=None):
        self.cfg = cfg
        self.log = log
        self.cache_dir = os.path.join(cfg.work_dir, "llm_cache")
        os.makedirs(self.cache_dir, exist_ok=True)
        self.lock = threading.Lock()
        self.tokens_in = 0
        self.tokens_out = 0
        self.by_key = {}
        self.recent = []
        self.blocked_until = 0.0
        self.hourly_limit = setting("HB_HOURLY_TOKENS")
        self.quota = None
        if self.hourly_limit < 0:
            raise ValueError("HB_HOURLY_TOKENS must be nonnegative")
        if self.hourly_limit:
            account = hashlib.sha256((cfg.api_base.rstrip("/") + "\0" + cfg.api_key).encode()).hexdigest()
            path = setting("HB_QUOTA_DB") or os.path.join(cfg.work_dir, "hourly_tokens.sqlite3")
            self.quota = HourlyQuota(path, account, self.hourly_limit)
        self.sem = threading.BoundedSemaphore(max(1, cfg.llm_parallel))

    def _save_cache(self, path, entry):
        # Writers (including other task processes) may finish the same request together.
        tmp = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.cache_dir, delete=False)
        try:
            with tmp:
                json.dump(entry, tmp, ensure_ascii=False)
            os.replace(tmp.name, path)
        finally:
            if os.path.exists(tmp.name):
                os.unlink(tmp.name)

    def last_hour(self):
        if self.quota:
            return self.quota.used()
        now = time.time()
        with self.lock:
            self.recent = [(t, n) for t, n in self.recent if now - t < 3600]
            return sum(n for _, n in self.recent)

    def quota_blocked(self):
        return time.time() < self.blocked_until or bool(self.quota and self.last_hour() >= self.hourly_limit)

    def _check_request_budget(self, tag):
        if self.cfg.token_limit_reached(self.tokens, self.cfg.token_budget):
            raise BudgetExceeded(f"{self.tokens} tokens used")
        key, _, role = tag.partition(":")
        if role.split(":", 1)[0] in MATH_ROLES and self.cfg.token_limit_reached(self.used(key), self.cfg.sol_tokens):
            raise BudgetExceeded(f"{key}: {self.used(key)} tokens used")

    def _account_usage(self, tag, usage):
        prompt = usage.get("prompt_tokens", 0)
        completion = usage.get("completion_tokens", 0)
        key = tag.partition(":")[0]
        now = time.time()
        with self.lock:
            self.tokens_in += prompt
            self.tokens_out += completion
            self.by_key[key] = self.by_key.get(key, 0) + prompt + completion
            if not self.quota:
                self.recent = [(t, n) for t, n in self.recent if now - t < 3600]
                self.recent.append((now, prompt))

    def used(self, key):
        return self.by_key.get(key, 0)

    @property
    def tokens(self):
        return self.tokens_in + self.tokens_out

    @contextmanager
    def _request_slot(self, tag):
        _check_deadline()
        left = _deadline_left()
        if left is None:
            self.sem.acquire()
        elif not self.sem.acquire(timeout=max(0, left - 45)):
            raise BudgetExceeded("run deadline while waiting for an API slot")
        try:
            _check_deadline()
            self._check_request_budget(tag)
            yield
        finally:
            self.sem.release()

    def _reserve(self, estimate, wait_until, tag):
        if not self.quota:
            return None
        if estimate > self.hourly_limit:
            raise BudgetExceeded(f"{tag}: estimated prompt of {estimate} exceeds hourly input budget {self.hourly_limit}")
        while True:
            _check_deadline()
            reservation, delay = self.quota.reserve(estimate)
            if reservation is not None:
                return reservation
            left = wait_until - time.time()
            if left <= 0:
                raise BudgetExceeded(f"{tag}: hourly input-token budget exhausted")
            _sleep(min(delay, 5, left))

    def _event(self, name, **fields):
        if self.log:
            self.log.event(name, **fields)

    def _send(self, request, stream, tools, estimate, quota_until, tag):
        with self._request_slot(tag):
            reservation = self._reserve(estimate, quota_until, tag)
            started = time.monotonic()
            try:
                with urllib.request.urlopen(request, timeout=_req_timeout()) as response:
                    if stream and "event-stream" in (response.headers.get("Content-Type") or ""):
                        result, usage = _read_stream(response)
                    else:
                        packet = json.loads(response.read())
                        message = packet["choices"][0]["message"]
                        result = message if tools else message.get("content") or ""
                        usage = packet.get("usage") or {}
            except urllib.error.HTTPError:
                if self.quota:
                    self.quota.finish(reservation, None)
                raise
            # With an ambiguous transport failure the reservation ages out naturally.
            if not usage or usage.get("prompt_tokens") is None:
                usage = dict(usage or {}, prompt_tokens=estimate)
            if usage.get("completion_tokens") is None:
                output = json.dumps(result, ensure_ascii=False) if tools else result
                usage["completion_tokens"] = max(0, len(output) // 3)
            if self.quota:
                self.quota.finish(reservation, usage["prompt_tokens"])
            self._account_usage(tag, usage)
        self._event("llm", tag=tag, tokens_in=usage["prompt_tokens"], tokens_out=usage["completion_tokens"],
                    seconds=round(time.monotonic() - started, 1))
        return result, usage

    def _request(self, body, tag, tools=False):
        url = self.cfg.api_base.rstrip("/") + "/v1/chat/completions"
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {self.cfg.api_key}"}
        # Before the provider returns prompt_tokens, reserve an estimate for this request only.
        prompt = json.dumps([body["messages"], body.get("tools", [])], ensure_ascii=False).encode()
        estimate = max(1, (len(prompt) + 3) // 4)
        quota_until = time.time() + setting("HB_QUOTA_WAIT")
        busy_until = time.time() + 1800
        failures, delay = 0, 5.0
        while failures < 8:
            stream = not tools and setting("HB_STREAM") and not self._no_stream
            params = dict(body, stream=True, stream_options={"include_usage": True}) if stream else body
            request = urllib.request.Request(url, data=json.dumps(params).encode(), method="POST", headers=headers)
            try:
                return self._send(request, stream, tools, estimate, quota_until, tag)
            except urllib.error.HTTPError as exc:
                detail = exc.read(300).decode(errors="replace")
                retry_after = _retry_after(exc.headers)
                if stream and exc.code in (400, 415, 422, 501):
                    self._no_stream = True
                    self._event("llm_stream_off", code=exc.code, msg=detail[:150])
                    continue
                if exc.code == 429 and "concurrency" in detail and time.time() < busy_until:
                    pause = retry_after if retry_after is not None else 1.5 + random.random() * 3
                    self._event("llm_concurrency_wait", tag=tag, backoff_seconds=round(pause, 3))
                    _sleep(pause)
                    continue
                if exc.code == 429 and "insufficient_quota" in detail:
                    left = quota_until - time.time()
                    if left <= 0:
                        raise BudgetExceeded(f"{tag}: provider quota wait expired") from exc
                    pause = retry_after if retry_after is not None else 45 + random.random() * 30
                    self.blocked_until = time.time() + min(pause, left)
                    self._event("llm_quota_wait", tag=tag)
                    _sleep(min(pause, left))
                    continue
                if exc.code not in (402, 408, 409, 429, 500, 502, 503, 504):
                    raise RuntimeError(f"LLM HTTP {exc.code}: {detail}") from exc
                self._event("llm_retry", tag=tag, code=exc.code, msg=detail[:150])
                pause = retry_after if retry_after is not None else delay + random.random() * 2
            except (TimeoutError, urllib.error.URLError, ConnectionError, http.client.IncompleteRead,
                    json.JSONDecodeError) as exc:
                self._event("llm_retry", tag=tag, code=type(exc).__name__, msg=str(exc)[:150])
                pause = delay
            failures += 1
            if failures < 8:
                _sleep(pause)
                delay = min(delay * 2, 60)
        raise RuntimeError("LLM: too many retries")

    def chat_tools(self, messages, tools, temperature=0.4, max_tokens=3000, tag=""):
        body = {"model": self.cfg.model, "messages": messages, "tools": tools, "temperature": temperature,
                "max_tokens": max_tokens}
        message, _ = self._request(body, tag, tools=True)
        return message

    def chat(self, messages, temperature=0.7, sample=0, max_tokens=None, tag=""):
        """One completion. Cached requests consume no quota and sample distinguishes alternatives."""
        body = {"model": self.cfg.model, "messages": messages, "temperature": temperature,
                "max_tokens": max_tokens or self.cfg.max_tokens}
        key = hashlib.sha1(json.dumps([body, sample], ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        path = os.path.join(self.cache_dir, key + ".json")
        try:
            with open(path, encoding="utf-8") as cached:
                return json.load(cached)["text"]
        except FileNotFoundError:
            pass
        except (ValueError, KeyError, TypeError) as err:
            self._event("llm_cache_invalid", key=key, error=type(err).__name__)
        result, usage = self._request(body, tag)
        self._save_cache(path, {"text": result, "usage": usage, "tag": tag})
        return result


def extract_code(text, prefer=("python", "py", "cpp", "c++")):
    blocks = re.findall(r"```([\w+]*)\s*\n(.*?)```", text, flags=re.S)
    if not blocks:
        return None, None
    for want in prefer:
        for lang, code in blocks:
            if lang.lower() == want:
                return ("cpp" if want in ("cpp", "c++") else "py"), code
    lang, code = max(blocks, key=lambda b: len(b[1]))
    return ("cpp" if "#include" in code else "py"), code


def extract_json(text):
    m = re.search(r"```json\s*\n(.*?)```", text, flags=re.S)
    cand = m.group(1) if m else text
    start = min([i for i in (cand.find("{"), cand.find("[")) if i >= 0], default=-1)
    if start < 0:
        return None
    for end in range(len(cand), start, -1):
        if cand[end - 1] in "}]":
            try:
                return json.loads(cand[start:end])
            except json.JSONDecodeError:
                continue
    return None
