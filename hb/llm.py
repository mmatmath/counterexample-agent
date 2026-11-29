"""Minimal OpenAI-compatible client (stdlib only) with disk cache, retries and a token budget."""
import hashlib
import json
import os
import random
import re
import threading
import time
import urllib.error
import urllib.request


class BudgetExceeded(Exception):
    pass


class LLM:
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

    def chat_tools(self, messages, tools, temperature=0.4, max_tokens=3000, tag=""):
        """One completion with OpenAI function calling. Returns the assistant message dict (content, tool_calls).
        Raises RuntimeError if the endpoint does not support tools (the caller degrades gracefully)."""
        if self.tokens >= self.cfg.token_budget:
            raise BudgetExceeded(f"{self.tokens} tokens used")
        body = json.dumps({"model": self.cfg.model, "messages": messages, "tools": tools, "temperature": temperature,
                           "max_tokens": max_tokens}).encode()
        url = self.cfg.api_base.rstrip("/") + "/v1/chat/completions"
        delay = 5.0
        for attempt in range(8):
            req = urllib.request.Request(url, data=body, method="POST", headers={
                "Content-Type": "application/json", "Authorization": f"Bearer {self.cfg.api_key}"})
            try:
                with self.sem:
                    t0 = time.time()
                    with urllib.request.urlopen(req, timeout=float(os.environ.get("HB_LLM_TIMEOUT", 600))) as r:
                        js = json.loads(r.read())
                msg = js["choices"][0]["message"]
                u = js.get("usage") or {}
                with self.lock:
                    self.tokens_in += u.get("prompt_tokens", 0)
                    self.tokens_out += u.get("completion_tokens", 0)
                    self.recent.append((time.time(), u.get("prompt_tokens", 0) + u.get("completion_tokens", 0)))
                    k = tag.split(":")[0]
                    self.by_key[k] = self.by_key.get(k, 0) + u.get("prompt_tokens", 0) + u.get("completion_tokens", 0)
                if self.log:
                    self.log.event("llm", tag=tag, tokens_in=u.get("prompt_tokens", 0),
                                   tokens_out=u.get("completion_tokens", 0), seconds=round(time.time() - t0, 1))
                return msg
            except urllib.error.HTTPError as e:
                text = e.read()[:300]
                if e.code in (400, 404, 422):
                    raise RuntimeError(f"tools not supported or bad request: {e.code} {text!r}")
                if e.code in (402, 408, 409, 429, 500, 502, 503, 504):
                    time.sleep(delay + random.random() * 2)
                    delay = min(delay * 2, 60)
                    continue
                raise RuntimeError(f"LLM HTTP {e.code}: {text!r}")
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                time.sleep(delay)
        raise RuntimeError("LLM unavailable")

    def used(self, key):
        return self.by_key.get(key, 0)

    @property
    def tokens(self):
        return self.tokens_in + self.tokens_out

    def chat(self, messages, temperature=0.7, sample=0, max_tokens=None, tag=""):
        """One completion. `sample` makes otherwise identical requests distinct (and cacheable)."""
        if self.tokens >= self.cfg.token_budget:
            raise BudgetExceeded(f"{self.tokens} tokens used")
        body = {"model": self.cfg.model, "messages": messages, "temperature": temperature,
                "max_tokens": max_tokens or self.cfg.max_tokens}
        key = hashlib.sha1(json.dumps([body, sample], ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        path = os.path.join(self.cache_dir, key + ".json")
        if os.path.exists(path):
            return json.load(open(path))["text"]
        url = self.cfg.api_base.rstrip("/") + "/v1/chat/completions"
        data = json.dumps(body).encode()
        delay = 5.0
        failures = 0
        busy_until = time.time() + 1800   # concurrency-limit waits are cheap: keep trying up to 30 min
        quota_until = time.time() + float(os.environ.get("HB_QUOTA_WAIT", 3600))
        quota_logged = False
        while failures < 8:
            req = urllib.request.Request(url, data=data, method="POST", headers={
                "Content-Type": "application/json", "Authorization": f"Bearer {self.cfg.api_key}"})
            try:
                with self.sem:
                    t0 = time.time()
                    with urllib.request.urlopen(req, timeout=float(os.environ.get("HB_LLM_TIMEOUT", 600))) as r:
                        js = json.loads(r.read())
                text = js["choices"][0]["message"]["content"] or ""
                u = js.get("usage") or {}
                with self.lock:
                    self.tokens_in += u.get("prompt_tokens", 0)
                    self.tokens_out += u.get("completion_tokens", 0)
                    self.recent.append((time.time(), u.get("prompt_tokens", 0) + u.get("completion_tokens", 0)))
                    k = tag.split(":")[0]
                    self.by_key[k] = self.by_key.get(k, 0) + u.get("prompt_tokens", 0) + u.get("completion_tokens", 0)
                json.dump({"text": text, "usage": u, "tag": tag}, open(path, "w"), ensure_ascii=False)
                if self.log:
                    self.log.event("llm", tag=tag, tokens_in=u.get("prompt_tokens", 0),
                                   tokens_out=u.get("completion_tokens", 0), seconds=round(time.time() - t0, 1))
                return text
            except urllib.error.HTTPError as e:
                msg = e.read()[:300]
                if e.code == 429 and b"concurrency" in msg and time.time() < busy_until:
                    # contest API: "too many simultaneous generations" -> just wait for a free slot
                    time.sleep(1.5 + random.random() * 3)
                    continue
                if e.code == 429 and b"insufficient_quota" in msg and time.time() < quota_until:
                    # hourly token window exhausted -> wait for it to slide instead of losing the role
                    if self.log and not quota_logged:
                        self.log.say(f"LLM: hourly token quota exhausted, waiting ({tag})")
                        self.log.event("llm_quota_wait", tag=tag)
                    quota_logged = True
                    self.blocked_until = time.time() + 90   # roles do CPU work meanwhile (run.py)
                    time.sleep(45 + random.random() * 30)
                    continue
                if e.code in (402, 408, 409, 429, 500, 502, 503, 504):   # 402: quota reserve / in-flight budget
                    failures += 1
                    if self.log:
                        self.log.event("llm_retry", tag=tag, code=e.code, msg=msg.decode(errors="replace")[:150])
                    time.sleep(delay + random.random() * 2)
                    delay = min(delay * 2, 60)
                    continue
                raise RuntimeError(f"LLM HTTP {e.code}: {msg!r}")
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                failures += 1
                time.sleep(delay)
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
