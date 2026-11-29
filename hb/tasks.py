"""Task discovery.

The exact layout of the contest archive is not known in advance, so discovery is heuristic
and can always be overridden by a `task.json` in the task folder:

    {"id": "4", "statement": "statement.md", "correct": "author.cpp",
     "wrong": {"1": "wrong1.cpp", "2": "wrong2.py", ...}}

Heuristics (per sub-folder of --tasks):
  * statement  = statement*/problem*/условие*/README* or the only .md/.txt/.html/.pdf
  * correct    = code file whose name contains correct/author/model/ok/ref/main/solution w/o a digit
  * wrong      = code files whose name contains a digit 1..9 -> that digit is the solution number
Run `python run.py inspect --tasks DIR` and check the output before the real run.
"""
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field

CODE_EXT = (".cpp", ".cc", ".cxx", ".c", ".py", ".java")
TEXT_EXT = (".md", ".txt", ".html", ".htm", ".tex", ".pdf")
CORRECT_RE = re.compile(r"(correct|author|model|ok|ref|main|solution|sol|right|good|true|правил|автор)", re.I)
WRONG_RE = re.compile(r"(wrong|bad|incorrect|hack|bug|неправ)", re.I)


@dataclass
class Task:
    id: str
    dir: str
    statement: str
    correct: str
    wrong: dict = field(default_factory=dict)  # sol_no -> path


def read_text(path):
    path = os.fspath(path)
    if path.lower().endswith(".pdf"):
        try:
            result = subprocess.run(["pdftotext", "-layout", path, "-"], capture_output=True, timeout=60)
        except FileNotFoundError:
            reason = "pdftotext is missing (install poppler-utils)"
        except subprocess.TimeoutExpired:
            reason = "pdftotext timed out after 60 seconds"
        except OSError as exc:
            reason = f"cannot run pdftotext: {exc}"
        else:
            if result.returncode == 0:
                text = result.stdout.decode(errors="replace")
                if text.strip():
                    return text
                reason = "pdftotext found no readable text"
            else:
                detail = result.stderr.decode(errors="replace").strip()[:300]
                reason = f"pdftotext exited with status {result.returncode}: {detail}"
        stem = os.path.splitext(path)[0]
        for suffix in (".md", ".txt"):
            alternate = stem + suffix
            if os.path.isfile(alternate):
                with open(alternate, encoding="utf-8", errors="replace") as f:
                    text = f.read()
                if text.strip():
                    print(f"Cannot read {path}: {reason}. Using {alternate}", file=sys.stderr)
                    return text
        raise ValueError(f"Cannot read statement {path}: {reason}. Supply {stem}.md or {stem}.txt")
    with open(path, encoding="utf-8", errors="replace") as f:
        text = f.read()
    if path.lower().endswith((".html", ".htm")):
        text = re.sub(r"<(script|style).*?</\1>", "", text, flags=re.S | re.I)
        text = re.sub(r"<br\s*/?>|</p>|</div>|</li>|</pre>", "\n", text, flags=re.I)
        text = re.sub(r"<[^>]+>", "", text)
        import html
        text = html.unescape(text)
    return text


def _task_id(dirname):
    m = re.search(r"\d+", dirname)
    return m.group(0) if m else dirname


def _discover_one(d):
    files = sorted(f for f in os.listdir(d) if os.path.isfile(os.path.join(d, f)))
    spec_path = os.path.join(d, "task.json")
    if os.path.exists(spec_path):
        js = json.load(open(spec_path))
        return Task(str(js.get("id", _task_id(os.path.basename(d)))), d,
                    os.path.join(d, js["statement"]), os.path.join(d, js["correct"]),
                    {str(k): os.path.join(d, v) for k, v in js["wrong"].items()})
    code = [f for f in files if f.lower().endswith(CODE_EXT)
            and not f.startswith(("gen", "validator", "checker", "tgen"))]
    texts = [f for f in files if f.lower().endswith(TEXT_EXT)]
    st = [f for f in texts if re.search(r"(statement|problem|условие|task|readme|legend)", f, re.I)] or texts
    statement = os.path.join(d, st[0]) if st else ""
    correct, wrong = "", {}
    for f in code:
        stem = os.path.splitext(f)[0]
        digits = re.findall(r"\d+", stem)
        if WRONG_RE.search(stem) and digits:
            wrong[digits[-1]] = os.path.join(d, f)
        elif CORRECT_RE.search(stem) and not digits:
            correct = os.path.join(d, f)
        elif digits and not correct and CORRECT_RE.search(stem):
            correct = os.path.join(d, f)
        elif digits:
            wrong[digits[-1]] = os.path.join(d, f)
    if not correct:
        rest = [os.path.join(d, f) for f in code if os.path.join(d, f) not in wrong.values()]
        if len(rest) == 1:
            correct = rest[0]
    return Task(_task_id(os.path.basename(d)), d, statement, correct, wrong)


def discover(root):
    tasks = []
    for name in sorted(os.listdir(root), key=lambda s: (len(s), s)):
        d = os.path.join(root, name)
        if os.path.isdir(d):
            t = _discover_one(d)
            if t.correct or t.wrong:
                tasks.append(t)
    if not tasks:
        t = _discover_one(root)                    # the folder itself is one task
        if t.correct and t.wrong:
            return [t]
        subs = [os.path.join(root, n) for n in os.listdir(root) if os.path.isdir(os.path.join(root, n))]
        if len(subs) == 1:                         # an archive with one top-level folder
            return discover(subs[0])
    return tasks
