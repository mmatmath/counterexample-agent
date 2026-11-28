from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from pathlib import Path
from queue import Empty, Queue
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener


class ModelError(RuntimeError):
    pass


class BudgetExceeded(ModelError):
    pass


class ProviderQuotaExceeded(BudgetExceeded):
    pass


class InvalidModelResponse(ModelError):
    pass


class ProviderUnavailable(ModelError):
    pass


class ModelDeadline(ModelError):
    pass


@dataclass(frozen=True)
class Caps:
    input: int
    output: int
    hourly_input: int
    hourly_output: int
    stage_input: int = 2000000
    stage_output: int = 1000000


class Ledger:
    def __init__(self, path: Path, run_id: str, caps: Caps):
        self.path, self.run_id, self.caps = path, run_id, caps
        with self.connect() as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                CREATE TABLE IF NOT EXISTS requests (
                    id INTEGER PRIMARY KEY, run_id TEXT NOT NULL,
                    task TEXT NOT NULL, role TEXT NOT NULL, started REAL NOT NULL,
                    reserved_input INTEGER NOT NULL, reserved_output INTEGER NOT NULL,
                    actual_input INTEGER, actual_output INTEGER,
                    status TEXT NOT NULL, elapsed REAL
                )
            """)
            if "provider" not in {row[1] for row in db.execute("PRAGMA table_info(requests)")}:
                db.execute("ALTER TABLE requests ADD COLUMN provider TEXT NOT NULL DEFAULT 'primary'")
            db.execute("CREATE INDEX IF NOT EXISTS by_run ON requests (run_id)")
            db.execute("CREATE INDEX IF NOT EXISTS by_hour ON requests (started)")
            db.execute("""CREATE TABLE IF NOT EXISTS skipped (
                run_id TEXT NOT NULL, provider TEXT NOT NULL, task TEXT NOT NULL,
                role TEXT NOT NULL, started REAL NOT NULL, status TEXT NOT NULL
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS skipped_by_run ON skipped (run_id)")

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=20)
        try:
            with db:
                yield db
        finally:
            db.close()

    def reserve(self, task: str, role: str, prompt: int, completion: int, provider: str = "primary",
                caps: Caps | None = None) -> int:
        now = time.time()
        quota = caps or self.caps
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for scope, query, args, input_cap, output_cap in (
                ("run", "run_id = ?", (self.run_id,), self.caps.input, self.caps.output),
                ("hourly", "provider = ? AND started >= ?", (provider, now - 3600),
                 quota.hourly_input, quota.hourly_output),
                ("stage", "provider = ?", (provider,), quota.stage_input, quota.stage_output),
            ):
                used_input, used_output = db.execute(f"""
                    SELECT COALESCE(SUM(COALESCE(actual_input, reserved_input)), 0),
                           COALESCE(SUM(COALESCE(actual_output, reserved_output)), 0)
                    FROM requests WHERE {query}
                """, args).fetchone()
                if used_input + prompt > input_cap or used_output + completion > output_cap:
                    reason = f"{task}/{role}: {scope} token budget would be exceeded"
                    if scope == "run":
                        raise BudgetExceeded(reason)
                    raise ProviderQuotaExceeded(reason)
            cursor = db.execute("""
                INSERT INTO requests (run_id, task, role, started, reserved_input, reserved_output, status, provider)
                VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)
            """, (self.run_id, task, role, now, prompt, completion, provider))
            return cursor.lastrowid

    def skip(self, provider: str, task: str, role: str, status: str) -> None:
        with self.connect() as db:
            db.execute("INSERT INTO skipped VALUES (?, ?, ?, ?, ?, ?)",
                       (self.run_id, provider, task, role, time.time(), status))

    def finish(self, request_id: int, status: str, usage: object) -> None:
        usage = usage if isinstance(usage, dict) else {}
        prompt = self._count(usage.get("prompt_tokens"))
        completion = self._count(usage.get("completion_tokens"))
        total = self._count(usage.get("total_tokens"))
        if total is not None:
            if prompt is None and completion is not None and total >= completion:
                prompt = total - completion
            if completion is None and prompt is not None and total >= prompt:
                completion = total - prompt
        with self.connect() as db:
            db.execute("""
                UPDATE requests SET actual_input = ?, actual_output = ?, status = ?, elapsed = ? - started
                WHERE id = ?
            """, (prompt, completion, status, time.time(), request_id))

    @staticmethod
    def _count(value: object) -> int | None:
        return value if type(value) is int and value >= 0 else None

    def report(self, all_runs: bool = False) -> dict:
        with self.connect() as db:
            db.row_factory = sqlite3.Row
            where, args = ("", ()) if all_runs else ("WHERE run_id = ?", (self.run_id,))
            rows = [dict(row) for row in db.execute(f"SELECT * FROM requests {where} ORDER BY id", args)]
            skipped = [dict(row) for row in db.execute(f"SELECT * FROM skipped {where} ORDER BY rowid", args)]

        def totals():
            return {"requests": 0, "skipped": 0, "actual_input": 0, "actual_output": 0,
                    "unreported_input_reserve": 0, "unreported_output_reserve": 0, "statuses": Counter()}

        result = {**totals(), "by_role": {}, "by_provider": {}, "events": rows, "skipped_events": skipped}
        for row in (*rows, *skipped):
            role = result["by_role"].setdefault(row["role"], totals())
            provider = result["by_provider"].setdefault(row["provider"], {**totals(), "by_role": {}})
            provider_role = provider["by_role"].setdefault(row["role"], totals())
            for target in (result, role, provider, provider_role):
                target["statuses"][row["status"]] += 1
                if "id" not in row:
                    target["skipped"] += 1
                    continue
                target["requests"] += 1
                for side in ("input", "output"):
                    actual = row[f"actual_{side}"]
                    target[f"actual_{side}"] += actual or 0
                    if actual is None:
                        target[f"unreported_{side}_reserve"] += row[f"reserved_{side}"]
        return result


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


class RequestDeadline(TimeoutError):
    pass


class Qwen:
    def __init__(self, endpoint: str, model: str, token: str, ledger: Ledger,
                 timeout: float, tokenizer_path: Path | None, parallel: int = 2, *,
                 provider: str = "primary", caps: Caps | None = None, deadline: float = float("inf")):
        endpoint = endpoint.rstrip("/")
        parsed = urlparse(endpoint)
        loopback = parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
        if not parsed.hostname or (parsed.scheme != "https" and not loopback):
            raise ModelError("use HTTPS for remote model endpoints")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ModelError("model endpoint must be a plain API URL")
        self.url = endpoint + "/chat/completions"
        self.model, self.token, self.ledger = model, token, ledger
        self.provider, self.caps = provider, caps
        self.timeout = timeout
        self.deadline = deadline
        self.slots = threading.BoundedSemaphore(parallel)
        self.rate_lock = threading.Lock()
        self.retry_at = 0.0
        self.tokenizer = None
        if tokenizer_path:
            from tokenizers import Tokenizer
            self.tokenizer = Tokenizer.from_file(str(tokenizer_path))

    def ask(self, task: str, role: str, system: str, prompt: str, max_output: int) -> dict:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0 or not self.slots.acquire(timeout=None if remaining == float("inf") else remaining):
            self.ledger.skip(self.provider, task, role, "wall_budget")
            raise ModelDeadline(f"{task}/{role}: wall budget exhausted")
        try:
            if not self.token:
                self.ledger.skip(self.provider, task, role, "missing_key")
                raise ProviderUnavailable(f"{task}/{role}: provider key is absent")
            with self.rate_lock:
                if self.retry_at > time.monotonic():
                    self.ledger.skip(self.provider, task, role, "deferred_429")
                    raise ProviderUnavailable(f"{task}/{role}: deferred after HTTP 429")
            return self.request(task, role, system, prompt, max_output)
        finally:
            self.slots.release()

    def request(self, task: str, role: str, system: str, prompt: str, max_output: int) -> dict:
        # The wrapper allowance covers the invisible chat template and special tokens.
        estimated = sum(len(self.tokenizer.encode(message, add_special_tokens=False).ids)
                        if self.tokenizer else len(message.encode("utf-8"))
                        for message in (system, prompt))
        reserved = estimated + max(64, (estimated + 9) // 10)
        if time.monotonic() >= self.deadline:
            self.ledger.skip(self.provider, task, role, "wall_budget")
            raise ModelDeadline(f"{task}/{role}: wall budget exhausted")
        try:
            request_id = self.ledger.reserve(task, role, reserved, max_output, self.provider, self.caps)
        except BudgetExceeded as error:
            scope = "provider_budget" if isinstance(error, ProviderQuotaExceeded) else "run_budget"
            self.ledger.skip(self.provider, task, role, scope)
            raise
        result, choice, status = None, {}, "transport_error"
        try:
            request = Request(self.url, json.dumps({
                "model": self.model, "messages": [
                    {"role": "system", "content": system}, {"role": "user", "content": prompt},
                ], "max_tokens": max_output, "temperature": 0.15,
            }, ensure_ascii=False).encode(), headers={
                "Content-Type": "application/json", "Authorization": "Bearer " + self.token,
            })
            result = json.loads(self.receive(request))
            choice = result["choices"][0]
            text = choice["message"]["content"].strip()
            start = text.find("{")
            if start == -1:
                raise ValueError("no JSON object")
            parsed, _ = json.JSONDecoder().raw_decode(text[start:])
            if not isinstance(parsed, dict):
                raise ValueError("expected an object")
            status = "ok"
            return parsed
        except HTTPError as error:
            status = f"http_{error.code}"
            if error.code == 429:
                retry = error.headers.get("Retry-After", "") if error.headers else ""
                try:
                    delay = int(retry) if retry.isascii() and retry.isdigit() else (
                        parsedate_to_datetime(retry).timestamp() - time.time())
                except (ValueError, TypeError, OverflowError, OSError, AttributeError):
                    delay = 15
                with self.rate_lock:
                    self.retry_at = max(self.retry_at, time.monotonic() + max(0, delay))
            unavailable = error.code in {401, 402, 403, 408, 429} or 500 <= error.code < 600
            raise (ProviderUnavailable if unavailable else ModelError)(f"{task}/{role}: HTTP {error.code}") from None
        except RequestDeadline:
            status = "wall_budget"
            raise ModelDeadline(f"{task}/{role}: wall budget exhausted") from None
        except (URLError, TimeoutError, OSError, HTTPException):
            if time.monotonic() >= self.deadline:
                status = "wall_budget"
                raise ModelDeadline(f"{task}/{role}: wall budget exhausted") from None
            raise ProviderUnavailable(f"{task}/{role}: transport error") from None
        except (AttributeError, KeyError, IndexError, TypeError, ValueError):
            truncated = isinstance(choice, dict) and choice.get("finish_reason") in ("length", "max_tokens")
            status = "truncated" if truncated else "bad_json"
            detail = "output token cap reached" if truncated else "malformed response"
            raise InvalidModelResponse(f"{task}/{role}: {detail}") from None
        finally:
            self.ledger.finish(request_id, status, result.get("usage") if isinstance(result, dict) else None)

    def receive(self, request: Request) -> bytearray:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise RequestDeadline

        def receive_body():
            try:
                with build_opener(NoRedirect()).open(request, timeout=min(self.timeout, remaining)) as response:
                    body = bytearray()
                    limit = 4 * 1024 * 1024
                    while chunk := response.read1(min(65536, limit + 1 - len(body))):
                        if time.monotonic() >= self.deadline:
                            raise RequestDeadline
                        body.extend(chunk)
                        if len(body) > limit:
                            raise ValueError("model response is too large")
                    return body
            except HTTPError as error:
                error.close()
                raise

        if remaining == float("inf"):
            return receive_body()

        # urllib's socket timeout bounds inactivity. Cap the caller's total wait as well,
        # including DNS and a provider that sends headers or body a little at a time.
        reply = Queue(maxsize=1)

        def fetch():
            try:
                reply.put((receive_body(), None))
            except Exception as error:
                reply.put((None, error))

        threading.Thread(target=fetch, daemon=True).start()
        try:
            body, error = reply.get(timeout=max(0, self.deadline - time.monotonic()))
        except Empty:
            raise RequestDeadline from None
        if error:
            raise error
        return body


class QwenFallback:
    def __init__(self, primary: Qwen, fallback: Qwen):
        self.primary, self.fallback = primary, fallback
        self.fallback.slots = primary.slots
        self.url, self.model = primary.url, primary.model

    def ask(self, task: str, role: str, system: str, prompt: str, max_output: int) -> dict:
        try:
            return self.primary.ask(task, role, system, prompt, max_output)
        except (ProviderQuotaExceeded, ProviderUnavailable):
            return self.fallback.ask(task, role, system, prompt, max_output)
