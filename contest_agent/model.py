from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener


class ModelError(RuntimeError):
    pass


class BudgetExceeded(ModelError):
    pass


class InvalidModelResponse(ModelError):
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
            db.execute("""
                CREATE TABLE IF NOT EXISTS requests (
                    id INTEGER PRIMARY KEY, run_id TEXT NOT NULL,
                    task TEXT NOT NULL, role TEXT NOT NULL, started REAL NOT NULL,
                    reserved_input INTEGER NOT NULL, reserved_output INTEGER NOT NULL,
                    actual_input INTEGER, actual_output INTEGER,
                    status TEXT NOT NULL, elapsed REAL
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS by_run ON requests (run_id)")
            db.execute("CREATE INDEX IF NOT EXISTS by_hour ON requests (started)")

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=20)
        try:
            with db:
                yield db
        finally:
            db.close()

    def reserve(self, task: str, role: str, prompt: int, completion: int) -> int:
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for query, args, input_cap, output_cap in (
                ("run_id = ?", (self.run_id,), self.caps.input, self.caps.output),
                ("started >= ?", (now - 3600,),
                 self.caps.hourly_input, self.caps.hourly_output),
                ("1 = 1", (), self.caps.stage_input, self.caps.stage_output),
            ):
                used_input, used_output = db.execute(f"""
                    SELECT COALESCE(SUM(COALESCE(actual_input, reserved_input)), 0),
                           COALESCE(SUM(COALESCE(actual_output, reserved_output)), 0)
                    FROM requests WHERE {query}
                """, args).fetchone()
                if used_input + prompt > input_cap or used_output + completion > output_cap:
                    raise BudgetExceeded(f"token budget would be exceeded for {task}/{role}")
            cursor = db.execute("""
                INSERT INTO requests (run_id, task, role, started, reserved_input, reserved_output, status)
                VALUES (?, ?, ?, ?, ?, ?, 'pending')
            """, (self.run_id, task, role, now, prompt, completion))
            return cursor.lastrowid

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
        result = {"requests": len(rows), "by_role": {}, "events": rows}
        for row in rows:
            role = result["by_role"].setdefault(row["role"], {"requests": 0})
            role["requests"] += 1
            for side in ("input", "output"):
                actual, reserved = row[f"actual_{side}"], row[f"reserved_{side}"]
                for target in (role, result):
                    for name, value in ((f"actual_{side}", actual or 0),
                                        (f"unreported_{side}_reserve", reserved if actual is None else 0)):
                        target[name] = target.get(name, 0) + value
        for side in ("input", "output"):
            result.setdefault(f"actual_{side}", 0)
            result.setdefault(f"unreported_{side}_reserve", 0)
        return result


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


class Qwen:
    def __init__(self, endpoint: str, model: str, token: str, ledger: Ledger,
                 timeout: float, tokenizer_path: Path | None, parallel: int = 2):
        endpoint = endpoint.rstrip("/")
        parsed = urlparse(endpoint)
        if (parsed.scheme != "https" and parsed.hostname not in {"127.0.0.1", "localhost"}) or not parsed.netloc:
            raise ModelError("use HTTPS for remote model endpoints")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ModelError("model endpoint must be a plain API URL")
        self.url = endpoint + "/chat/completions"
        self.model, self.token, self.ledger = model, token, ledger
        self.timeout = timeout
        self.slots = threading.BoundedSemaphore(parallel)
        self.rate_lock = threading.Lock()
        self.retry_at = 0.0
        self.tokenizer = None
        if tokenizer_path:
            from tokenizers import Tokenizer
            self.tokenizer = Tokenizer.from_file(str(tokenizer_path))

    def ask(self, task: str, role: str, system: str, prompt: str, max_output: int) -> dict:
        with self.slots:
            with self.rate_lock:
                if self.retry_at > time.monotonic():
                    raise ModelError(f"{task}/{role}: deferred after HTTP 429")
            return self.request(task, role, system, prompt, max_output)

    def request(self, task: str, role: str, system: str, prompt: str, max_output: int) -> dict:
        # The wrapper allowance covers the invisible chat template and special tokens.
        estimated = sum(len(self.tokenizer.encode(message, add_special_tokens=False).ids)
                        if self.tokenizer else len(message.encode("utf-8"))
                        for message in (system, prompt))
        reserved = estimated + max(64, (estimated + 9) // 10)
        request_id = self.ledger.reserve(task, role, reserved, max_output)
        result, choice, status = None, {}, "transport_error"
        try:
            request = Request(self.url, json.dumps({
                "model": self.model, "messages": [
                    {"role": "system", "content": system}, {"role": "user", "content": prompt},
                ], "max_tokens": max_output, "temperature": 0.15,
            }, ensure_ascii=False).encode(), headers={
                "Content-Type": "application/json", "Authorization": "Bearer " + self.token,
            })
            with build_opener(NoRedirect()).open(request, timeout=self.timeout) as response:
                result = json.loads(response.read(4 * 1024 * 1024))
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
                except (ValueError, TypeError, OverflowError, OSError):
                    delay = 15
                with self.rate_lock:
                    self.retry_at = max(self.retry_at, time.monotonic() + max(0, delay))
            raise ModelError(f"{task}/{role}: HTTP {error.code}") from None
        except (URLError, TimeoutError, OSError):
            raise ModelError(f"{task}/{role}: transport error") from None
        except (AttributeError, KeyError, IndexError, TypeError, ValueError):
            truncated = isinstance(choice, dict) and choice.get("finish_reason") in ("length", "max_tokens")
            status = "truncated" if truncated else "bad_json"
            detail = "output token cap reached" if truncated else "malformed response"
            raise InvalidModelResponse(f"{task}/{role}: {detail}") from None
        finally:
            self.ledger.finish(request_id, status, result.get("usage") if isinstance(result, dict) else None)
