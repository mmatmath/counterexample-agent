"""Talking to the judge through the official client.py: submit a ZIP, poll its verdicts.
Server feedback is a first-class signal: it confirms hacks and calibrates how much slower the judge is than us."""
import json
import os
import subprocess
import sys
from pathlib import Path
import time
import zipfile

from .config import setting


def client_path(explicit=None):
    chosen = explicit or setting("HB_CLIENT")
    if chosen:
        candidate = Path(chosen).expanduser()
        if not candidate.is_file():
            raise FileNotFoundError(f"Contest client does not exist: {candidate}")
        return candidate.resolve()
    repo = Path(__file__).resolve().parents[1]
    for root in dict.fromkeys((Path.cwd(), repo, repo.parent)):
        for candidate in (root / "client.py", root / "client" / "client.py"):
            if candidate.is_file():
                return candidate
    raise FileNotFoundError("Set HB_CLIENT to the contest client.py or pass its path explicitly")


def _client(*args, timeout=60, client=None):
    command = [sys.executable, str(client_path(client)), *args]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"error": {"code": "CLIENT_TIMEOUT", "seconds": timeout}}
    try:
        packet = json.loads(result.stdout.strip().splitlines()[-1])
        if isinstance(packet, dict):
            return packet
    except (IndexError, json.JSONDecodeError):
        pass
    return {"error": {"code": "BAD_CLIENT_OUTPUT", "returncode": result.returncode,
                      "stdout": result.stdout[-500:], "stderr": result.stderr[-500:]}}


def submit_files(paths, out_dir, log, label="sub", client=None):
    """paths: {problem_id: file}. Returns {problem_id: verdict} (HACKED / NOT_HACKED / INVALID_TEST / ...)."""
    if not paths:
        return {}
    os.makedirs(os.path.join(out_dir, "submissions"), exist_ok=True)
    z = os.path.join(out_dir, "submissions", f"{label}_{time.strftime('%H%M%S')}.zip")
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        for pid, f in sorted(paths.items()):
            zf.write(f, arcname=f"{pid}.in")
    for attempt in range(setting("HB_SUBMIT_RETRIES")):
        r = _client("submit", z, client=client)
        if "submission_id" in r:
            break
        log.say(f"submit failed ({r.get('error')}), retry in 31s")
        time.sleep(31)
    else:
        return {}
    sid = r["submission_id"]
    log.event("server_submit", zip=z, keys=sorted(paths), submission_id=sid)
    for _ in range(max(1, int(setting("HB_SUBMIT_WAIT") // 3))):
        time.sleep(3)
        s = _client("status", sid, timeout=30, client=client)
        if s.get("state") == "DONE":
            res = {k: (v if isinstance(v, str) else (v[0] if v else "UNKNOWN")) for k, v in s.get("results", {}).items()}
            log.event("server_result", submission_id=sid, results=res)
            return res
    return {}


def progress(client=None):
    r = _client("progress", client=client)
    return {k: v for k, v in (r.get("results") or {}).items()}
