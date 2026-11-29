"""Pack hacks into the contest ZIP (flat, `<task>-<sol>.in`) and submit through client.py."""
import os
import shlex
import subprocess
import time
import zipfile


def pack(cfg, state, only_new=True):
    hack_dir = os.path.join(cfg.out_dir, "hacks")
    keys = [k for k, v in sorted(state.data["hacks"].items())
            if not (only_new and v.get("submitted")) and v.get("verified") is not False]   # see `run.py verify`
    keys = [k for k in keys if os.path.exists(os.path.join(hack_dir, k + ".in"))]
    if not keys:
        return None, []
    zpath = os.path.join(cfg.out_dir, f"hacks_{time.strftime('%H%M%S')}.zip")
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for k in keys:
            z.write(os.path.join(hack_dir, k + ".in"), arcname=k + ".in")   # root of the archive, no folders
    return zpath, keys


def submit(cfg, state, log, dry=False):
    zpath, keys = pack(cfg, state)
    if not zpath:
        log.say("nothing new to submit")
        return False
    cmd = cfg.submit_cmd.format(zip=shlex.quote(os.path.abspath(zpath)))
    log.say(f"submit {len(keys)} hacks: {cmd}")
    if dry:
        return True
    for attempt in range(5):
        p = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=300)
        out = (p.stdout + p.stderr).strip()
        log.event("submit", zip=zpath, keys=keys, rc=p.returncode, out=out[-1000:], attempt=attempt)
        print(out[-2000:])
        if p.returncode == 0 and "429" not in out:
            for k in keys:
                state.data["hacks"][k]["submitted"] = True
            state.save()
            time.sleep(cfg.submit_pause)   # the system wants >= 30 s between submissions
            return True
        time.sleep(cfg.submit_pause * (attempt + 1))
    return False
