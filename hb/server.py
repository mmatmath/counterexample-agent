"""Talking to the judge through the official client.py: submit a ZIP, poll its verdicts.
Server feedback is a first-class signal: it confirms hacks and calibrates how much slower the judge is than us."""
import json
import os
import subprocess
import time
import zipfile

CLIENT = os.environ.get("HB_CLIENT", os.path.expanduser("~/hack/client/client.py"))


def _client(*args, timeout=60):
    p = subprocess.run(["python3", CLIENT, *args], capture_output=True, text=True, timeout=timeout)
    try:
        return json.loads(p.stdout.strip().splitlines()[-1])
    except Exception:
        return {"error": {"code": "BAD_CLIENT_OUTPUT", "stdout": p.stdout[-500:], "stderr": p.stderr[-500:]}}


def submit_files(paths, out_dir, log, label="sub"):
    """paths: {problem_id: file}. Returns {problem_id: verdict} (HACKED / NOT_HACKED / INVALID_TEST / ...)."""
    if not paths:
        return {}
    os.makedirs(os.path.join(out_dir, "submissions"), exist_ok=True)
    z = os.path.join(out_dir, "submissions", f"{label}_{time.strftime('%H%M%S')}.zip")
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        for pid, f in sorted(paths.items()):
            zf.write(f, arcname=f"{pid}.in")
    for attempt in range(int(os.environ.get("HB_SUBMIT_RETRIES", 10))):
        r = _client("submit", z)
        if "submission_id" in r:
            break
        log.say(f"submit failed ({r.get('error')}), retry in 31s")
        time.sleep(31)
    else:
        return {}
    sid = r["submission_id"]
    log.event("server_submit", zip=z, keys=sorted(paths), submission_id=sid)
    for _ in range(max(1, int(float(os.environ.get("HB_SUBMIT_WAIT", 360)) // 3))):
        time.sleep(3)
        s = _client("status", sid, timeout=30)
        if s.get("state") == "DONE":
            res = {k: (v if isinstance(v, str) else (v[0] if v else "UNKNOWN")) for k, v in s.get("results", {}).items()}
            log.event("server_result", submission_id=sid, results=res)
            return res
    return {}


def progress():
    r = _client("progress")
    return {k: v for k, v in (r.get("results") or {}).items()}
