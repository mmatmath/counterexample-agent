"""Translate a statement to declarative input constraints, at most once."""

import hashlib
import json
import os
import re
from urllib.error import URLError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

from skills.layout import check_plan


MODEL = "Qwen/Qwen3-Coder-Next"
MAX_OUTPUT = 512
SYSTEM = """Convert the programming problem into a complete input schema. Return one JSON object only.
Use {"answer":"integer|tokens|checker","blocks":[...],"relations":[...]}.
One row: {"fields":[{"name":"n","int":[1,100]},{"int":[0,"n"]}]}.
Repeated records: {"rows":"n","fields":[{"int":[0,100]},{"str":[1,20],"alphabet":"abc"}]}.
Vector: {"width":"n","item":{"int":[-100,100]},"unique":false,"sorted":false}.
Matrix: add "rows" to a vector. Counts and bounds can be integers or earlier named integers.
Graph: {"vertices":"n","edges":"m","connected":true,"parallel":false}. Undirected, 1-based, no loops.
For a tree use "tree":true and omit "edges". Relations: [["a","<=","b"]].
Preserve the exact order, all formats and constraints including guarantees outside Input.
Use integer for one unique integer, tokens for unique exact whitespace-delimited output,
checker for floats or multiple valid outputs. If any input rule cannot be represented, return
{"unsupported":"brief reason"}. Do not provide test data, source code, commands or explanations."""

INT = r"[+-]?(?:\d{1,10}\^\d{1,2}|\d{1,18})"


def number(value):
    base, sep, exponent = value.partition("^")
    if not sep:
        return int(base)
    sign = -1 if base.startswith("-") else 1
    return sign * abs(int(base)) ** int(exponent)


def messages(statement):
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": statement}]


def infer_locally(statement):
    """Recognize complete statement templates for bounded scalars and arrays."""
    parts = re.split(r"(?im)^#{1,6}[ \t]+(?:Формат ввода|Формат вывода|Примеры?|Input|Output|Examples?)[ \t]*$", statement)
    if len(parts) < 4 or re.search(r"гарантиру|всегда выполня|дополнительн\w* ограничен|guaranteed", statement, re.I):
        return None
    input_text = parts[1].replace("$", "").replace(r"\leq", "≤").replace(r"\le", "≤")
    input_text = " ".join(re.sub(r"([_^])\{([a-z0-9]+)\}", r"\1\2", input_text).split())
    output_text = " ".join(parts[2].split()).rstrip(".").casefold()
    if output_text not in (
        "одно число — ответ на задачу", "выведите одно целое число", "print one integer", "print a single integer",
    ):
        return None
    pair = re.fullmatch(
        rf"В первой строке вводится число ([A-Za-z]+), во второй [—–-] число ([A-Za-z]+)\. "
        rf"Оба числа натуральные, ({INT})\s*≤\s*\1,\s*\2\s*≤\s*({INT})\.",
        input_text,
        re.I,
    )
    if pair:
        low, high = (number(value) for value in pair.groups()[2:])
        if 1 <= low <= high:
            return {"answer": "integer", "blocks": [{"fields": [{"int": [low, high]}]} for _ in range(2)]}
    for header, row in (
        ("The first line contains an integer", r"The second line contains \1 integers"),
        ("В первой строке (?:дано|вводится) целое число", r"Во второй строке (?:даны|вводятся) \1 целых чисел"),
    ):
        array = re.fullmatch(
            rf"{header} ([a-z]) \(({INT})\s*≤\s*\1\s*≤\s*({INT})\)\. "
            rf"{row} ([a-z]_i) \(({INT})\s*≤\s*\4\s*≤\s*({INT})\)\.",
            input_text, re.I,
        )
        if array:
            name, low, high, _, minimum, maximum = array.groups()
            return {"answer": "integer", "blocks": [
                {"fields": [{"name": name, "int": [number(low), number(high)]}]},
                {"width": name, "item": {"int": [number(minimum), number(maximum)]}},
            ]}
    return None


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Planner:
    def __init__(self, endpoint, cache, limit):
        self.endpoint = endpoint
        self.cache = cache
        self.limit = limit
        self.usage = []
        if endpoint:
            parsed = urlparse(endpoint)
            if parsed.scheme != "https" and not (parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1")):
                raise ValueError("Qwen endpoint must use HTTPS (HTTP is allowed on localhost)")

    def plan(self, statement, schema_file=None):
        if schema_file is not None and schema_file.is_file():
            return check_plan(json.loads(schema_file.read_text(encoding="utf-8-sig"))), "schema"
        local = infer_locally(statement)
        if local is not None:
            return check_plan(local), "local"
        key = hashlib.sha256((MODEL + "\0" + SYSTEM + "\0" + statement).encode()).hexdigest()
        cached = self.cache / (key + ".json")
        if cached.is_file():
            return self.decode(cached.read_text(encoding="utf-8")), "cache"
        if not self.endpoint:
            raise ValueError("No complete local schema; provide input.json or enable Qwen")
        if any(request["statement"] == key for request in self.usage):
            raise ValueError("Qwen planning already attempted for this statement")
        if len(self.usage) >= self.limit:
            raise ValueError("Qwen request cap reached")
        api_key = os.getenv("QWEN_API_KEY")
        if not api_key:
            raise ValueError("Set QWEN_API_KEY to use the Qwen endpoint")

        request = Request(
            self.endpoint,
            data=json.dumps({"model": MODEL, "messages": messages(statement), "max_tokens": MAX_OUTPUT}).encode(),
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + api_key},
        )
        entry = {"statement": key, "prompt_tokens": None, "completion_tokens": None}
        self.usage.append(entry)
        try:
            with build_opener(NoRedirect()).open(request, timeout=45) as response:
                result = json.load(response)
            usage = result.get("usage") or {}
            entry.update(prompt_tokens=usage.get("prompt_tokens"), completion_tokens=usage.get("completion_tokens"))
            content = result["choices"][0]["message"]["content"]
            if not isinstance(content, str):
                raise ValueError("Qwen did not return text")
            value = self.parse(content)
            if isinstance(value, dict) and "unsupported" in value:
                self.cache.mkdir(parents=True, exist_ok=True)
                cached.write_text(content, encoding="utf-8")
                raise ValueError(f"Unsupported input constraints: {value['unsupported']}")
            plan = check_plan(value)
        except (URLError, KeyError, IndexError, TypeError) as error:
            raise ValueError(f"Qwen request failed: {error}") from error
        self.cache.mkdir(parents=True, exist_ok=True)
        cached.write_text(content, encoding="utf-8")
        return plan, "qwen"

    @staticmethod
    def parse(content):
        content = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", content.strip())
        return json.loads(content)

    def decode(self, content):
        value = self.parse(content)
        if isinstance(value, dict) and "unsupported" in value:
            raise ValueError(f"Unsupported input constraints: {value['unsupported']}")
        return check_plan(value)
