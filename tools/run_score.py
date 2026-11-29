"""Print a local scorecard for one start.sh run. Usage: python3 tools/run_score.py RUN_DIR."""
import argparse
import hashlib
import json
import re
import sys
import zipfile
import zlib
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hb.tasks import discover


def load_object(path):
    try:
        with path.open(encoding="utf-8") as stream:
            obj = json.load(stream)
        if not isinstance(obj, dict):
            raise ValueError("expected a JSON object")
        return obj
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        print(f"Cannot read {path}: {exc}", file=sys.stderr)
        return None


def local_counts(folder, expected):
    counts = Counter(expected=len(expected))
    state = load_object(folder / "state.json")
    hacks = state.get("hacks") if state is not None else None
    if not isinstance(hacks, dict):
        counts["unknown" if (folder / "state.json").exists() else "missing"] = len(expected)
        return counts
    for key in expected:
        if key not in hacks:
            counts["missing"] += 1
            continue
        record = hacks[key]
        file = folder / "hacks" / (key + ".in")
        if (not isinstance(record, dict) or record.get("verdict") not in ("WA", "RE", "TLE", "MLE")
                or not isinstance(record.get("strategy"), str) or not record["strategy"]
                or not isinstance(record.get("info"), str) or not record["info"]
                or type(record.get("size")) is not int or record["size"] <= 0
                or not file.is_file() or file.stat().st_size != record["size"]
                or ("verified" in record and type(record["verified"]) is not bool)):
            counts["unknown"] += 1
            continue
        counts["initial"] += 1
        if "verified" not in record:
            counts["pending"] += 1
        elif record["verified"]:
            counts["reverified"] += 1
        else:
            counts["failed"] += 1
    return counts


def model_counts(path):
    counts = Counter()
    if not path.is_file():
        return counts
    bad = 0
    with path.open("rb") as stream:
        for line in stream:
            try:
                event = json.loads(line)
                if not isinstance(event, dict):
                    raise ValueError("expected an event")
                if event.get("kind") == "llm":
                    counts["calls"] += 1
                    for key in ("tokens_in", "tokens_out"):
                        n = event.get(key)
                        if type(n) is int and n >= 0:
                            counts[key] += n
                        else:
                            bad += 1
                elif event.get("kind") == "math_review" and event.get("stage") == "review":
                    counts["reviews"] += 1
            except ValueError:
                bad += 1
    if bad:
        print(f"{path}: {bad} unreadable records or missing token counts", file=sys.stderr)
    return counts


def archive_contents(path):
    """Hash each named member so separately created ZIPs can be compared across order and timestamps."""
    try:
        with zipfile.ZipFile(path) as archive:
            result = {}
            for name in archive.namelist():
                if name in result:
                    raise ValueError(f"duplicate member {name}")
                with archive.open(name) as member:
                    digest = hashlib.sha256()
                    for block in iter(lambda: member.read(256 * 1024), b""):
                        digest.update(block)
                    result[name] = digest.digest()
        return result
    except (OSError, ValueError, EOFError, RuntimeError, zlib.error, zipfile.BadZipFile) as exc:
        print(f"Cannot read {path}: {exc}", file=sys.stderr)
        return None


def matching_reports(run, statuses, current):
    """Link a verdict table to an archived submission with identical inputs, even for truncated JSON log lines."""
    reports = sorted(run.glob("submit_*.txt"))
    if (run / "final_report.txt").is_file():
        reports.append(run / "final_report.txt")
    seen = set()
    for report in reports:
        body = report.read_text(encoding="utf-8", errors="replace")
        if body in seen:
            continue
        seen.add(body)
        if "SERVER RESULTS (" not in body:
            continue
        before, table = body.rsplit("SERVER RESULTS (", 1)
        rows = dict(re.findall(r"^\s*(\S+)\s+(\w+)\s+local=", table, re.MULTILINE))
        if rows != statuses:
            continue
        submitted = re.findall(r'^server_submit .*?"zip":\s*("(?:[^"\\]|\\.)*")', before, re.MULTILINE)
        result_ids = re.findall(r'^server_result .*?"submission_id":\s*"([^"]+)"', before, re.MULTILINE)
        if len(submitted) != 1 or len(result_ids) != 1:
            continue
        sent_ids = re.findall(r'^server_submit .*?"submission_id":\s*"([^"]+)"', before, re.MULTILINE)
        if sent_ids and sent_ids != result_ids:
            continue
        saved = run / "final" / "submissions" / Path(json.loads(submitted[0])).name
        if not saved.is_file():
            continue
        sent = archive_contents(saved)
        if sent == current and all(key + ".in" in sent for key in rows):
            yield f"{report.name}, {saved.name}, submission {result_ids[0]}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    run = parser.parse_args().run_dir
    task_input = run / "tasks_input"
    if not task_input.is_dir():
        parser.error(f"missing {task_input}")
    expected = {}
    for task in discover(str(task_input)):
        if task.id in expected:
            parser.error(f"duplicate task id {task.id}")
        expected[task.id] = {f"{task.id}-{sol}" for sol in task.wrong}
    all_keys = {key for group in expected.values() for key in group}
    if not all_keys:
        parser.error(f"no expected solutions found in {task_input}")

    cols = ("expected", "initial", "reverified", "failed", "pending", "missing", "unknown",
            "calls", "tokens_in", "tokens_out", "reviews")
    print("task " + " ".join(cols))
    total = Counter()
    for tid, group in expected.items():
        folder = run / ("out_" + tid)
        counts = local_counts(folder, group) + model_counts(folder / "log.jsonl")
        print(tid, *(counts[k] for k in cols))
        total.update(counts)
    print("TOTAL", *(total[k] for k in cols))
    print(f"Initial local confirmations {total['initial']}/{len(all_keys)}: "
          f"{total['reverified']} reproduced, {total['failed']} failed recheck, {total['pending']} await recheck.")
    print(f"Qwen: {total['calls']} logged requests, {total['tokens_in'] + total['tokens_out']} tokens, "
          f"{total['reviews']} completed peer reviews.")

    final = run / "final"
    current = archive_contents(final / "hacks.zip") if (final / "hacks.zip").is_file() else None
    if current is None:
        print("Current ZIP: unavailable.")
    else:
        packed = {key for key in all_keys if key + ".in" in current}
        print(f"Current ZIP: {len(packed)}/{len(all_keys)} expected solutions; {len(current)} entries.")
        print("Members:", ", ".join(sorted(current)) or "none")
    statuses = load_object(final / "final_server_results.json")
    if not statuses or any(not isinstance(v, str) for v in statuses.values()):
        print("Server: no recorded verdict map.")
        return
    observed = {k: v for k, v in statuses.items() if k in all_keys}
    for status, count in sorted(Counter(observed.values()).items()):
        print(f"Server JSON: {status} {count}/{len(all_keys)}")
    print("Server status is cumulative for previously solved entries; HACKED cannot identify which test earned it.")
    matches = list(matching_reports(run, statuses, current)) if current is not None else []
    if matches:
        print("Same verdict table and identical ZIP inputs:", " | ".join(matches))
    else:
        print("Could not tie the server JSON to the current ZIP from the saved submission reports and archives.")


if __name__ == "__main__":
    main()
