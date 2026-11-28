"""Run the frozen holdout through the CLI and independent judges."""

import argparse
from collections import Counter
from contextlib import contextmanager
from datetime import datetime
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
from zipfile import ZipFile, ZipInfo

from fixtures import FIRST, PLANS, REVISED


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
from contest_agent.agent import PLAN_PROMPT  # noqa: E402
from contest_agent.pack import load_tasks  # noqa: E402
from contest_agent.verify import CONFIRMED  # noqa: E402


MOCK_MODEL = "holdout-scripted"
OLD_ARCHIVE = "e434586764baf5953565dab67f8d09570314592605637c4698ff496ccc72afca"
OLD_PLANS = {
    "101": "plans/5db5b2703f7278a314996288f3efa2520f25a127bd19ecf42dd87aac05aee659.json",
    "102": "plans/fa1f044bfe5ecc55e0c39649d65c9bc93d81378afd3e4107b28927d2b5117ec0.json",
    "103": "plan-failures/7be3266f30d4a000769ac80c0f26474eb8270bdaafba85e772c1e53c7a10ebf7.json",
}
CLASSES = {
    "101": ["string runs", ["run length", "boundary"]],
    "102": ["state reachability", ["transition", "forbidden states"]],
    "103": ["minimum graph construction", ["construction", "connectivity"]],
    "grid": ["grid traversal", ["unreachable RE", "illegal diagonal WA"]],
    "interval": ["optimal interval selection", ["touching endpoints", "incorrect greedy order", "correct alternative"]],
    "paths": ["weighted shortest paths", ["unweighted traversal", "parallel edges"]],
    "ranges": ["range queries", ["signed 32-bit overflow", "inclusive bound"]],
}
ARMS = {
    "local": ["--mode", "local", "--ablate", "properties"],
    "legacy-one": ["--feedback-rounds", "1"],
    "tool-one": ["--feedback-rounds", "0", "--tool-rounds", "1"],
    "tool-two": ["--feedback-rounds", "1", "--tool-rounds", "1"],
    "tool-two-diff": ["--feedback-rounds", "1", "--tool-rounds", "1", "--code-diff"],
}
SETTINGS = ["--cases", "8", "--model-cases", "2", "--hypotheses", "2", "--jobs", "2",
            "--model-jobs", "2", "--timeout", "2", "--wall", "60", "--repair-rounds", "0",
            "--input-budget", "250000", "--output-budget", "36000", "--audit-inputs"]
SEEDS = [11, 29, 47]


def hash_bytes(value):
    return hashlib.sha256(value).hexdigest()


def normalized(path):
    return path.read_bytes().replace(b"\r\n", b"\n")


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def task_files():
    return sorted(path for path in (HERE / "tasks").glob("*/*")
                  if path.is_file() and path.suffix in {".md", ".py", ".cpp"})


def frozen_files(v1):
    paths = sorted([*task_files(), *HERE.glob("judges/*/*.py"),
                    HERE / "fixtures.py", HERE / "experiment.py"])
    new = {path.relative_to(HERE).as_posix(): hash_bytes(normalized(path)) for path in paths}
    old = {}
    if v1:
        if hash_bytes((v1 / "tasks.zip").read_bytes()) != OLD_ARCHIVE:
            raise ValueError("original holdout archive does not match its frozen SHA-256")
        for task, name in OLD_PLANS.items():
            for path in (v1.parent / name, v1 / "judges" / task / "validator.py", v1 / "judges" / task / "checker.py"):
                old[path.relative_to(v1.parent).as_posix()] = hash_bytes(normalized(path))
    return new, old


def make_bundle(output, v1):
    archive, judges = output / "tasks.zip", output / "judges"
    with ZipFile(archive, "w") as target:
        for path in task_files():
            target.writestr(ZipInfo(path.relative_to(HERE / "tasks").as_posix()), normalized(path))
        if v1:
            with ZipFile(v1 / "tasks.zip") as source:
                for name in sorted(source.namelist()):
                    if not name.endswith("/"):
                        target.writestr(ZipInfo(name), source.read(name))
    ignore_cache = shutil.ignore_patterns("__pycache__", "*.pyc")
    shutil.copytree(HERE / "judges", judges, ignore=ignore_cache)
    if v1:
        for task in OLD_PLANS:
            shutil.copytree(v1 / "judges" / task, judges / task, ignore=ignore_cache)
    return archive, judges


def install_plans(state, archive, endpoint, v1):
    for task in load_tasks(archive):
        cache_key = hash_bytes(json.dumps([task.fingerprint, PLAN_PROMPT, endpoint + "/chat/completions",
                                           MOCK_MODEL]).encode()) + ".json"
        if task.id in PLANS:
            folder, plan = "plans", PLANS[task.id]
        else:
            path = v1.parent / OLD_PLANS[task.id]
            folder, plan = path.parent.name, json.loads(path.read_text(encoding="utf-8"))
        (state / folder).mkdir(exist_ok=True, parents=True)
        write_json(state / folder / cache_key, plan)


def mock_proposal(prompt):
    key = next((key for key in FIRST if f"{key}-" in prompt), None)
    if key is None:
        return {"hypothesis": "No authored replay for this original task.", "cases": []}
    divider = "\nFeedback from executing your previous proposals: "
    if divider in prompt:
        try:
            feedback = json.loads(prompt.split(divider, 1)[1])
        except ValueError:
            feedback = []
        if isinstance(feedback, dict) and any(
                item["status"] in {"invalid", "generation_error", "pass", "duplicate"}
                for item in feedback["observations"]):
            return {"hypothesis": "Repair generation and test a structural boundary.",
                    "generator": f"function generate(seed,family,size) {{ const cases={json.dumps(REVISED[key])};"
                                 " return cases[size === 1 ? 0 : cases.length-1]; }"}
    return {"hypothesis": "Try a small legal case and refine the shape.",
            "cases": FIRST[key], "generator": "function generate() { throw new Error('incomplete generator'); }"}


@contextmanager
def mock_api():
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            system, user = (item["content"] for item in request["messages"])
            if not system.startswith("Find tests"):
                self.send_error(400, "Frozen plan missing")
                return
            reply = json.dumps(mock_proposal(user))
            usage = {"prompt_tokens": (len((system + user).encode()) + 3) // 4,
                     "completion_tokens": (len(reply.encode()) + 3) // 4}
            payload = json.dumps({"choices": [{"message": {"content": reply}}], "usage": usage}).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1"
        finally:
            server.shutdown()
            worker.join()


def command(state, *args):
    cmd = [sys.executable, "-m", "contest_agent", "--state", str(state), *map(str, args)]
    result = subprocess.run(cmd, cwd=ROOT, env=os.environ | {"HOLDOUT_MOCK_KEY": "loopback",
                                                             "PYTHONIOENCODING": "utf-8"},
                            capture_output=True, encoding="utf-8", timeout=100)
    if result.returncode:
        raise RuntimeError(f"{args[0]} failed: {result.stderr}")
    return json.loads(result.stdout)


def read_metrics(search, checked):
    local_counts = Counter()
    for counts in search["families"].values():
        local_counts.update(counts)
    return {
        **{key: checked[key] for key in ("confirmed", "targets", "mean_per_task", "local_findings",
                                       "false_positives", "unchecked", "witness_validation", "counts", "by_family")},
        "input_audit": checked["input_audit"],
        "unique_local_valid": local_counts["valid"],
        "generation_errors": local_counts["generation_error"],
        "local_timeouts": local_counts["timeout"],
        "timeouts_or_output_candidates": search.get("timing_candidates", 0),
        "tasks": {t["task"]: [sum(s in CONFIRMED for s in t["witnesses"].values()), t["targets"]]
                  for t in checked["tasks"]},
        "elapsed_seconds": search.get("elapsed_seconds"),
        "model_usage": {key: search["usage"][key] for key in
                        ("requests", "actual_input", "actual_output", "by_role", "by_provider", "statuses")}
                       if "usage" in search else {},
    }


def preflight(archive, judges, output):
    checks = {"interval": ("2 2 3", "2 1 3", "2 1 2", "1 2"),
              "103": ("1 2 3", "1 1 4", "1 1 2", "0")}
    outcomes = {}
    for task in load_tasks(archive):
        if task.id not in checks:
            continue
        raw, answer = task.samples[0]
        inp, out, gold = [output / f"preflight-{task.id}-{name}.txt" for name in ("in", "out", "gold")]
        inp.write_text(raw, encoding="utf-8")
        gold.write_text(answer, encoding="utf-8")
        checker = judges / task.id / "checker.py"
        statuses = []
        for proposal in checks[task.id]:
            out.write_text(proposal + "\n", encoding="utf-8")
            rc = subprocess.run([sys.executable, "-I", str(checker), str(inp), str(out), str(gold)],
                                capture_output=True, timeout=5).returncode
            statuses.append(rc)
        if statuses[:2] != [0, 0] or any(code not in (1, 2) for code in statuses[2:]):
            raise ValueError(f"semantic checker preflight failed: {task.id} {statuses}")
        outcomes[task.id] = statuses
    return outcomes


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--include-v1", type=Path)
    cli.add_argument("--out", type=Path)
    cli.add_argument("--freeze", action="store_true", help="create the manifest before any measurements")
    args = cli.parse_args()
    v1 = args.include_v1.resolve() if args.include_v1 else None
    new, old = frozen_files(v1)
    manifest_file = HERE / "manifest.json"
    frozen = {"seeds": SEEDS, "classes": CLASSES, "arms": ARMS, "base_flags": SETTINGS,
              "v1_archive_sha256": OLD_ARCHIVE, "files": new, "v1_files": old}
    if args.freeze:
        if manifest_file.exists():
            cli.error("manifest already exists")
        frozen["frozen_at_local"] = datetime.now().astimezone().isoformat(timespec="seconds")
        write_json(manifest_file, frozen)
        return
    locked = json.loads(manifest_file.read_text(encoding="utf-8"))
    if revision := locked.get("harness_revision"):
        locked["files"]["experiment.py"] = revision["experiment_sha256"]
    for key, value in frozen.items():
        if key == "v1_files" and not v1:
            continue
        if locked[key] != value:
            cli.error(f"frozen experiment changed: {key}")
    if not args.out:
        cli.error("provide --out for the results")
    output = args.out.resolve()
    output.mkdir(parents=True)
    archive, judges = make_bundle(output, v1)
    summary = {"kind": "loopback mock with frozen plans", "archive_sha256": hash_bytes(archive.read_bytes()),
               "includes_v1": bool(v1), "preflight_checker_exit_codes": preflight(archive, judges, output),
               "runs": {}}
    write_json(output / "summary.json", summary)
    with mock_api() as endpoint:
        for seed in SEEDS:
            runs = summary["runs"][str(seed)] = {}
            for name, arm in ARMS.items():
                state = output / str(seed) / name
                install_plans(state, archive, endpoint, v1)
                search = command(state, "run", archive, "--seed", seed, "--endpoint", endpoint,
                                 "--model", MOCK_MODEL, "--api-key-env", "HOLDOUT_MOCK_KEY",
                                 *SETTINGS, *arm, "--zip", state / "witnesses.zip")
                report = state / "runs" / f"{search['run_id']}.json"
                checked = command(state, "verify", archive, report, judges, "--timeout", "2")
                write_json(state / "verification.json", checked)
                runs[name] = read_metrics(search, checked)
                for reduced in search.get("ablation", []):
                    reduced_file = state / "without-properties.json"
                    write_json(reduced_file, reduced)
                    reduced_checked = command(state, "verify", archive, reduced_file, judges, "--timeout", "2")
                    write_json(state / "without-properties-verified.json", reduced_checked)
                    runs["local-without-properties"] = read_metrics(reduced, reduced_checked)
                print(seed, name, f"{checked['confirmed']}/{checked['targets']}", flush=True)
                write_json(output / "summary.json", summary)


if __name__ == "__main__":
    main()
