"""Minimal OpenAI-compatible client (stdlib only) with disk cache, retries and a token budget."""
import hashlib
import json
import os
import random
import re
import tempfile
import threading
import time
import urllib.error
import urllib.request


class BudgetExceeded(Exception):
    pass

def _deadline_left():
    """Seconds left until the run's hard deadline (HB_DEADLINE, epoch seconds), or None if there is none."""
    d = float(os.environ.get("HB_DEADLINE", 0) or 0)
    return d - time.time() if d else None


def _check_deadline():
    left = _deadline_left()
    if left is not None and left < 45:
        raise BudgetExceeded("the run's time budget is over (HB_DEADLINE)")


def _req_timeout():
    t = float(os.environ.get("HB_LLM_TIMEOUT", 300))
    left = _deadline_left()
    return max(10.0, min(t, left - 30)) if left is not None else t




def _iter_lines(r, text):
    """Yield raw SSE lines; `text` is only passed so that callers can inspect partial output on errors."""
    for raw in r:
        yield raw

def _read_stream(r):
    """Server-sent events of an OpenAI-compatible streamed completion -> (text, usage)."""
    text, usage = [], {}
    try:
        lines = list(_iter_lines(r, text))
    except (OSError, ValueError) as e:
        got = "".join(text)
        if re.search(chr(96) * 3 + r"[\w+]*\n.*?" + chr(96) * 3, got, re.S):
            return got, usage
        raise ConnectionError(f"stream broken: {e!r}")
    for raw in lines:
        line = raw.decode("utf-8", "replace").strip()
        if not line.startswith("data:"):
            continue
        d = line[5:].strip()
        if d == "[DONE]":
            break
        try:
            js = json.loads(d)
        except ValueError:
            continue
        if js.get("error"):
            got = "".join(text)
            fence = chr(96) * 3
            if got.count(fence) >= 2 and got.rstrip().endswith(fence) or re.search(fence + r"[\w+]*\n.*?" + fence, got, re.S):
                return got, usage          # the answer is already complete: keep it
            raise ConnectionError(f"stream error: {str(js['error'])[:200]}")
        for ch in js.get("choices") or []:
            c = (ch.get("delta") or {}).get("content")
            if c:
                text.append(c)
        if js.get("usage"):
            usage = js["usage"]
        left = _deadline_left()
        if left is not None and left < 20:
            raise BudgetExceeded("the run's time budget is over (during a streamed answer)")
    return "".join(text), usage


class LLM:
    _no_stream = False          # set once if the server refuses streaming

    def __init__(self, cfg, log=None):
        self.cfg = cfg
        self.log = log
        self.cache_dir = os.path.join(cfg.work_dir, "llm_cache")
        os.makedirs(self.cache_dir, exist_ok=True)
        self.lock = threading.Lock()
        self.tokens_in = 0
        self.tokens_out = 0
        self.by_key = {}   # "<task>-<sol>" (tag prefix) -> tokens, for the per-solution budget
        self.recent = []   # (time, tokens) of the last hour: sliding-window quota accounting
        self.blocked_until = 0.0
        self.hourly_limit = int(os.environ.get("HB_HOURLY_TOKENS", 0)) or None
        self.sem = threading.Semaphore(cfg.llm_parallel)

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
        now = time.time()
        with self.lock:
            self.recent = [(t, n) for t, n in self.recent if now - t < 3600]
            return sum(n for _, n in self.recent)

    def quota_blocked(self):
        """True while the API reported an exhausted quota, or our own sliding-hour count is at the limit."""
        if time.time() < self.blocked_until:
            return True
        return bool(self.hourly_limit and self.last_hour() >= 0.95 * self.hourly_limit)

    def _check_request_budget(self, tag):
        if self.cfg.token_limit_reached(self.tokens, self.cfg.token_budget):
            raise BudgetExceeded(f"{self.tokens} tokens used")
        key, _, role = tag.partition(":")
        if role.split(":", 1)[0] == "math_review" and self.cfg.token_limit_reached(self.used(key), self.cfg.sol_tokens):
            raise BudgetExceeded(f"{key}: {self.used(key)} tokens used")

    def _account_usage(self, tag, usage):
        prompt = usage.get("prompt_tokens", 0)
        completion = usage.get("completion_tokens", 0)
        key = tag.partition(":")[0]
        with self.lock:
            self.tokens_in += prompt
            self.tokens_out += completion
            self.by_key[key] = self.by_key.get(key, 0) + prompt + completion
            self.recent.append((time.time(), prompt + completion))

    def chat_tools(self, messages, tools, temperature=0.4, max_tokens=3000, tag=""):
        """One completion with OpenAI function calling. Returns the assistant message dict (content, tool_calls).
        Raises RuntimeError if the endpoint does not support tools (the caller degrades gracefully)."""
        self._check_request_budget(tag)
        _check_deadline()
        body = json.dumps({"model": self.cfg.model, "messages": messages, "tools": tools, "temperature": temperature,
                           "max_tokens": max_tokens}).encode()
        url = self.cfg.api_base.rstrip("/") + "/v1/chat/completions"
        delay = 5.0
        for attempt in range(8):
            req = urllib.request.Request(url, data=body, method="POST", headers={
                "Content-Type": "application/json", "Authorization": f"Bearer {self.cfg.api_key}"})
            try:
                with self.sem:
                    _check_deadline()
                    self._check_request_budget(tag)
                    t0 = time.time()
                    with urllib.request.urlopen(req, timeout=_req_timeout()) as r:
                        js = json.loads(r.read())
                    msg = js["choices"][0]["message"]
                    u = js.get("usage") or {"prompt_tokens": len(body) // 4,
                                            "completion_tokens": len(json.dumps(msg, ensure_ascii=False)) // 3}
                    self._account_usage(tag, u)
                if self.log:
                    self.log.event("llm", tag=tag, tokens_in=u.get("prompt_tokens", 0),
                                   tokens_out=u.get("completion_tokens", 0), seconds=round(time.time() - t0, 1))
                return msg
            except urllib.error.HTTPError as e:
                text = e.read()[:300]
                if e.code in (400, 404, 422):
                    raise RuntimeError(f"tools not supported or bad request: {e.code} {text!r}")
                if e.code in (402, 408, 409, 429, 500, 502, 503, 504):
                    _check_deadline(); time.sleep(delay + random.random() * 2)
                    delay = min(delay * 2, 60)
                    continue
                raise RuntimeError(f"LLM HTTP {e.code}: {text!r}")
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                _check_deadline(); time.sleep(delay)
        raise RuntimeError("LLM unavailable")

    def used(self, key):
        return self.by_key.get(key, 0)

    @property
    def tokens(self):
        return self.tokens_in + self.tokens_out

    def chat(self, messages, temperature=0.7, sample=0, max_tokens=None, tag=""):
        """One completion. `sample` makes otherwise identical requests distinct (and cacheable)."""
        self._check_request_budget(tag)
        body = {"model": self.cfg.model, "messages": messages, "temperature": temperature,
                "max_tokens": max_tokens or self.cfg.max_tokens}
        key = hashlib.sha1(json.dumps([body, sample], ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        path = os.path.join(self.cache_dir, key + ".json")
        try:
            with open(path, encoding="utf-8") as cached:
                return json.load(cached)["text"]
        except (FileNotFoundError, ValueError, KeyError, TypeError):
            # Older versions could leave a partial entry after an interrupted write.
            pass
        _check_deadline()
        url = self.cfg.api_base.rstrip("/") + "/v1/chat/completions"
        delay = 5.0
        failures = 0
        busy_until = time.time() + 1800   # concurrency-limit waits are cheap: keep trying up to 30 min
        quota_until = time.time() + float(os.environ.get("HB_QUOTA_WAIT", 3600))
        quota_logged = False
        while failures < 8:
            stream = os.environ.get("HB_STREAM", "1") != "0" and not LLM._no_stream
            data = json.dumps(dict(body, stream=True, stream_options={"include_usage": True}) if stream else body).encode()
            req = urllib.request.Request(url, data=data, method="POST", headers={
                "Content-Type": "application/json", "Authorization": f"Bearer {self.cfg.api_key}"})
            try:
                with self.sem:
                    _check_deadline()
                    self._check_request_budget(tag)
                    t0 = time.time()
                    with urllib.request.urlopen(req, timeout=_req_timeout()) as r:
                        if stream and "event-stream" in (r.headers.get("Content-Type") or ""):
                            text, u = _read_stream(r)
                        else:
                            js = json.loads(r.read())
                            text = js["choices"][0]["message"]["content"] or ""
                            u = js.get("usage") or {}
                    if not u:   # a stream without usage: estimate it for accounting
                        u = {"prompt_tokens": len(data) // 4, "completion_tokens": len(text) // 3}
                    self._account_usage(tag, u)
                self._save_cache(path, {"text": text, "usage": u, "tag": tag})
                if self.log:
                    self.log.event("llm", tag=tag, tokens_in=u.get("prompt_tokens", 0),
                                   tokens_out=u.get("completion_tokens", 0), seconds=round(time.time() - t0, 1))
                return text
            except urllib.error.HTTPError as e:
                msg = e.read()[:300]
                if stream and e.code in (400, 415, 422, 501):     # streaming not supported: plain requests
                    LLM._no_stream = True
                    if self.log:
                        self.log.event("llm_stream_off", code=e.code, msg=msg.decode(errors="replace")[:150])
                    continue
                if e.code == 429 and b"concurrency" in msg and time.time() < busy_until:
                    # contest API: "too many simultaneous generations" -> just wait for a free slot
                    _check_deadline(); time.sleep(1.5 + random.random() * 3)
                    continue
                if e.code == 429 and b"insufficient_quota" in msg and time.time() < quota_until:
                    # hourly token window exhausted -> wait for it to slide instead of losing the role
                    if self.log and not quota_logged:
                        self.log.say(f"LLM: hourly token quota exhausted, waiting ({tag})")
                        self.log.event("llm_quota_wait", tag=tag)
                    quota_logged = True
                    self.blocked_until = time.time() + 90   # roles do CPU work meanwhile (run.py)
                    _check_deadline(); time.sleep(min(45 + random.random() * 30, max(1, (_deadline_left() or 1e9) - 45)))
                    continue
                if e.code in (402, 408, 409, 429, 500, 502, 503, 504):   # 402: quota reserve / in-flight budget
                    failures += 1
                    if self.log:
                        self.log.event("llm_retry", tag=tag, code=e.code, msg=msg.decode(errors="replace")[:150])
                    _check_deadline(); time.sleep(delay + random.random() * 2)
                    delay = min(delay * 2, 60)
                    continue
                raise RuntimeError(f"LLM HTTP {e.code}: {msg!r}")
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError, ValueError) as e:
                failures += 1
                if self.log:
                    self.log.event("llm_retry", tag=tag, code=type(e).__name__, msg=str(e)[:150])
                _check_deadline(); time.sleep(delay)
                delay = min(delay * 2, 60)
        raise RuntimeError("LLM: too many retries")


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
